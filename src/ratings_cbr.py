"""Рейтинги из реестра ЦБ РФ (ratings.cbr.ru).

Публичные страницы портала без JS не рендерят выдачу, но есть bitrix-ajax:

    POST https://ratings.cbr.ru/bitrix/services/main/ajax.php
         ?mode=ajax&c=prr.form&action=searchRating
    body: fields[inn]=<ИНН>&page=N   (+ csrf-токен и cookies с главной)

Ответ — список рейтинговых действий: агентство (kraName), значение
(ratingValue), прогноз (prediction), дата (releaseDate), тип действия
(ratingAction), объект (objectName/objectType).
"""
from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

logger = logging.getLogger(__name__)

BASE = "https://ratings.cbr.ru"
AJAX = f"{BASE}/bitrix/services/main/ajax.php?mode=ajax&c=prr.form&action=searchRating"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# Шкала: чем больше, тем выше. Учитываются приставки ru/RU/(RU)/ruXX.
_SCALE = ["D", "C", "CC", "CCC-", "CCC", "CCC+", "B-", "B", "B+",
          "BB-", "BB", "BB+", "BBB-", "BBB", "BBB+",
          "A-", "A", "A+", "AA-", "AA", "AA+", "AAA"]
_SCORE = {code: i + 1 for i, code in enumerate(_SCALE)}

_OUTLOOK = {"STA": "стаб", "POS": "поз", "NEG": "нег", "DEV": "разв", "": ""}


@dataclass
class RatingAction:
    agency: str
    value: str
    outlook: str
    date: dt.date | None
    action: str
    object_name: str
    object_type: str
    inn: str

    @property
    def code(self) -> str | None:
        """Нормализованный код рейтинга (AAA, BBB-, ...) без ru/RU."""
        m = re.match(r"^\s*(?:ru|RU)?\s*([A-D]{1,3}[+-]?)", self.value or "")
        return m.group(1).upper() if m else None

    @property
    def score(self) -> int:
        return _SCORE.get(self.code or "", 0)

    @property
    def withdrawn(self) -> bool:
        return bool(re.match(r"^\s*WD", self.action or "", re.I))

    @property
    def is_issuer(self) -> bool:
        """Рейтинг эмитента, а не выпуска/программы."""
        t = (self.object_type or "").upper()
        return not any(k in t for k in ("ВЫПУСК", "ISSUE", "ОБЛИГАЦ", "BOND"))


@dataclass
class AgencyRating:
    agency: str
    value: str
    outlook: str
    date: dt.date
    review_date: dt.date
    score: int


@dataclass
class IssuerRatings:
    inn: str
    actions: list[RatingAction] = field(default_factory=list)
    agencies: list[AgencyRating] = field(default_factory=list)       # рейтинг эмитента
    bond_agencies: list[AgencyRating] = field(default_factory=list)  # рейтинг выпусков

    @property
    def effective(self) -> list[AgencyRating]:
        """Что показываем: рейтинг эмитента, иначе — рейтинги выпусков."""
        return self.agencies or self.bond_agencies

    @property
    def level(self) -> str:
        if self.agencies:
            return "эмитент"
        if self.bond_agencies:
            return "выпуск"
        return ""

    @property
    def nearest_review(self) -> dt.date | None:
        dates = [a.review_date for a in self.effective]
        return min(dates) if dates else None

    def summary(self) -> str:
        """«Эксперт РА ruBBB+ стаб (12.03.2026); АКРА A-(RU) стаб»."""
        parts = []
        for a in sorted(self.effective, key=lambda x: -x.score):
            parts.append(f"{_short_agency(a.agency)} {a.value} {a.outlook} ({a.date:%d.%m.%Y})")
        text = "; ".join(parts)
        if text and not self.agencies:
            text += " — рейтинг выпуска"
        return text


def _short_agency(name: str) -> str:
    n = (name or "").replace('"', "").replace("«", "").replace("»", "").strip()
    low = n.lower()
    if "эксперт" in low:
        return "Эксперт РА"
    if "акра" in low or "acra" in low:
        return "АКРА"
    if "нкр" in low or "nkr" in low:
        return "НКР"
    if "нра" in low or "nra" in low:
        return "НРА"
    if "национальные кредитные рейтинги" in low:
        return "НКР"
    if "национальное рейтинговое агентство" in low:
        return "НРА"
    return n


class CbrRatings:
    """Клиент реестра кредитных рейтингов ЦБ."""

    def __init__(self, timeout: float = 40.0):
        self._client = httpx.Client(timeout=timeout, follow_redirects=True,
                                    headers={"User-Agent": UA})
        self._csrf = ""
        self._ready = False

    def __enter__(self) -> "CbrRatings":
        self._init_session()
        return self

    def __exit__(self, *exc) -> None:
        self._client.close()

    def _init_session(self) -> None:
        resp = self._client.get(f"{BASE}/")
        resp.raise_for_status()
        m = re.search(r'bitrix_sessid":"([a-f0-9]{32})"', resp.text)
        self._csrf = m.group(1) if m else ""
        self._ready = True

    def _post(self, inn: str, page: int) -> dict[str, Any] | None:
        if not self._ready:
            self._init_session()
        body = ("fields[formSearh]=quick&fields[captchaCode]=&fields[dateFrom]=&fields[dateTo]="
                "&fields[ratingName]=&fields[inn]=" + inn +
                "&fields[isin]=&fields[koNumber]=&page=" + str(page))
        resp = self._client.post(AJAX, content=body, headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "bx-ajax": "true",
            "x-bitrix-site-id": "s1",
            "x-bitrix-csrf-token": self._csrf,
            "Referer": f"{BASE}/",
        })
        if resp.status_code != 200:
            return None
        try:
            data = resp.json()
        except ValueError:
            return None
        if data.get("status") != "success":
            # сессия протухла — обновляем и пробуем ещё раз
            self._init_session()
            return None
        return data.get("data") or {}

    def fetch(self, inn: str) -> IssuerRatings:
        """Все рейтинговые действия по ИНН."""
        inn = re.sub(r"\D", "", str(inn or ""))
        result = IssuerRatings(inn=inn)
        if not inn:
            return result

        page, pages = 1, 1
        while page <= pages:
            data = self._post(inn, page)
            if data is None:
                data = self._post(inn, page)   # вторая попытка после переинициализации
                if data is None:
                    break
            pages = int(data.get("pageCount") or 1)
            for row in data.get("itemList") or []:
                action = RatingAction(
                    agency=row.get("kraName") or "",
                    value=row.get("ratingValue") or "",
                    outlook=_OUTLOOK.get((row.get("prediction") or "")[:3], ""),
                    date=_parse_date(row.get("releaseDate")),
                    action=row.get("ratingAction") or "",
                    object_name=row.get("objectName") or "",
                    object_type=row.get("objectType") or "",
                    inn=str(row.get("inn") or ""),
                )
                result.actions.append(action)
            page += 1

        result.agencies = _latest_per_agency(
            [a for a in result.actions if a.is_issuer], drop_withdrawn=True)
        result.bond_agencies = _latest_per_agency(
            [a for a in result.actions if not a.is_issuer], drop_withdrawn=False)
        return result


def _parse_date(value: Any) -> dt.date | None:
    m = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})$", str(value or "").strip())
    if not m:
        return None
    return dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))


def _latest_per_agency(actions: list[RatingAction],
                       drop_withdrawn: bool = True) -> list[AgencyRating]:
    """Последнее действие каждого агентства.

    drop_withdrawn=True  — рейтинг эмитента: если последнее действие отзыв, рейтинга нет;
    drop_withdrawn=False — рейтинги выпусков: отзыв относится к конкретному выпуску,
    поэтому берём последнее живое присвоение по агентству.
    """
    best: dict[str, RatingAction] = {}
    for a in actions:
        if not a.date or not a.code:
            continue
        if not drop_withdrawn and a.withdrawn:
            continue
        key = _short_agency(a.agency)
        cur = best.get(key)
        if cur is None or a.date > cur.date:
            best[key] = a

    out: list[AgencyRating] = []
    for agency, a in best.items():
        if a.withdrawn:
            continue
        out.append(AgencyRating(
            agency=agency,
            value=a.value,
            outlook=a.outlook,
            date=a.date,
            review_date=_add_year(a.date),
            score=a.score,
        ))
    return sorted(out, key=lambda x: -x.score)


def _add_year(d: dt.date) -> dt.date:
    try:
        return d.replace(year=d.year + 1)
    except ValueError:            # 29 февраля
        return d.replace(year=d.year + 1, day=28)


def add_year(d: dt.date) -> dt.date:
    return _add_year(d)
