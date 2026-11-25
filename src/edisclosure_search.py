"""Работа с e-disclosure.ru через реальный браузер (видимые клики и переходы).

Сайт закрыт antibot-челленджем (ServicePipe): обычные HTTP-запросы получают
JS-загрузчик и редирект на /xpvnsulc/. Проходит только реальный браузер,
поэтому все действия выполняются в окне Chromium:

  * поиск компании  — ввод в поле, нажатие кнопки «Искать», чтение таблицы выдачи;
  * реквизиты       — переход на карточку /portal/company.aspx?id=...

Одна браузерная сессия обслуживает весь пакет запросов; cookies сохраняются
в data/edisclosure_state.json, чтобы в следующий раз капчу не решать.
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright

logger = logging.getLogger(__name__)

BASE = "https://www.e-disclosure.ru"
SEARCH_PAGE = f"{BASE}/poisk-po-kompaniyam"
STATE_FILE = Path("data/edisclosure_state.json")
CACHE_FILE = Path("data/edisclosure_search_cache.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")


class EdisclosureSearch:
    """Одна браузерная сессия -> поиск компаний и чтение карточек."""

    def __init__(self, headless: bool = False, cache_file: Path = CACHE_FILE):
        self.headless = headless
        self.cache_file = cache_file
        self.cache: dict[str, Any] = {}
        if cache_file.exists():
            self.cache = json.loads(cache_file.read_text(encoding="utf-8"))
        self._pw = None
        self._browser = None
        self._ctx = None
        self._page = None

    # ---------- жизненный цикл ----------
    def __enter__(self) -> "EdisclosureSearch":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def start(self) -> None:
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(
            headless=self.headless,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        kwargs: dict[str, Any] = dict(user_agent=UA, locale="ru-RU",
                                      viewport={"width": 1280, "height": 900})
        if STATE_FILE.exists():
            kwargs["storage_state"] = str(STATE_FILE)
        self._ctx = self._browser.new_context(**kwargs)
        self._ctx.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        self._page = self._ctx.new_page()
        self._open_search_page()

    def close(self) -> None:
        try:
            if self._ctx:
                STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
                self._ctx.storage_state(path=str(STATE_FILE))
        except Exception:
            pass
        for obj, meth in ((self._page, "close"), (self._ctx, "close"),
                          (self._browser, "close"), (self._pw, "stop")):
            try:
                if obj:
                    getattr(obj, meth)()
            except Exception:
                pass

    # ---------- antibot ----------
    def _open_search_page(self, attempts: int = 2) -> None:
        for attempt in range(1, attempts + 1):
            logger.info("e-disclosure: открываю страницу поиска (попытка %d)", attempt)
            try:
                self._page.goto(SEARCH_PAGE, timeout=90_000, wait_until="domcontentloaded")
            except Exception as exc:
                logger.warning("goto: %s", exc)
            if self._wait_ready(limit=240):
                logger.info("antibot пройден — работаю в этой сессии")
                return
            logger.warning("antibot не пройден: если в окне видна капча — решите её, "
                           "скрипт ждёт (до 4 минут на попытку)")
        raise RuntimeError("e-disclosure: antibot не пройден")

    def _wait_ready(self, limit: int = 240) -> bool:
        t0 = time.time()
        while time.time() - t0 < limit:
            time.sleep(1.5)
            try:
                if "xpvnsulc" in self._page.url:
                    continue
                ok = self._page.evaluate(
                    "() => { const b = document.querySelector('#sendButton');"
                    " const l = document.querySelector('#page-loader');"
                    " return !!b && !(l && l.offsetParent); }")
                if ok:
                    return True
            except Exception:
                continue
        return False

    # ---------- поиск (видимые действия) ----------
    def search(self, query: str, size: int = 25, use_cache: bool = True) -> list[dict]:
        """Ввести название, нажать «Искать», прочитать таблицу выдачи."""
        key = query.strip().lower()
        if use_cache and key in self.cache:
            return self.cache[key]

        page = self._page
        if "poisk-po-kompaniyam" not in page.url:
            page.goto(SEARCH_PAGE, timeout=90_000, wait_until="domcontentloaded")
            self._wait_ready(limit=120)

        try:
            page.select_option("select[name=pageSize]", str(size))
        except Exception:
            pass

        page.click("#textfield")
        page.fill("#textfield", "")
        page.type("#textfield", query, delay=25)
        page.click("#sendButton")

        html = ""
        for _ in range(25):
            time.sleep(0.8)
            try:
                html = page.eval_on_selector("#searchResults", "el => el.innerHTML")
            except Exception:
                continue
            if "Найдено" in html or "<table" in html:
                break

        items = parse_results_table(html)
        self.cache[key] = items
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.cache_file.write_text(json.dumps(self.cache, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
        return items

    # ---------- карточка компании (переход по странице) ----------
    def company_info(self, company_id: int) -> dict:
        """Открыть карточку компании и прочитать реквизиты (ИНН, ОГРН, названия)."""
        page = self._page
        try:
            page.goto(f"{BASE}/portal/company.aspx?id={company_id}",
                      timeout=90_000, wait_until="domcontentloaded")
        except Exception as exc:
            logger.warning("карточка %s: %s", company_id, exc)
            return {}
        for _ in range(20):
            try:
                if page.eval_on_selector_all("td.field-name", "els => els.length") > 0:
                    break
            except Exception:
                pass
            time.sleep(0.7)
        try:
            return parse_company_card(page.content())
        except Exception as exc:
            logger.warning("карточка %s: разбор не удался (%s)", company_id, exc)
            return {}


def company_card_url(company_id: int, doc_type: int = 3) -> str:
    return f"{BASE}/portal/files.aspx?id={company_id}&type={doc_type}"


def parse_results_table(html: str) -> list[dict]:
    """Разобрать таблицу выдачи поиска в список компаний."""
    from lxml import html as LH

    if not html or "<table" not in html:
        return []
    doc = LH.fromstring(f"<div>{html}</div>")
    out: list[dict] = []
    for tr in doc.xpath("//tr[td]"):
        cells = tr.xpath("./td")
        if len(cells) < 6:
            continue
        link = cells[0].xpath(".//a")
        if not link:
            continue
        href = link[0].get("href") or ""
        m = re.search(r"id=(\d+)", href)
        if not m:
            continue
        last = (cells[4].text_content() or "").strip()
        day = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", last)
        out.append({
            "id": int(m.group(1)),
            "name": (link[0].text_content() or "").strip(),
            "district": (cells[1].text_content() or "").strip(),
            "region": (cells[2].text_content() or "").strip(),
            "branch": (cells[3].text_content() or "").strip(),
            "last_activity": f"{day.group(3)}-{day.group(2)}-{day.group(1)}" if day else "",
            "doc_count": int(re.sub(r"\D", "", cells[5].text_content() or "0") or 0),
            "url": f"{BASE}/portal/files.aspx?id={m.group(1)}&type=3",
        })
    return out


def parse_company_card(html: str) -> dict:
    """Разобрать карточку /portal/company.aspx: поля «field-name» -> значение."""
    from lxml import html as LH

    doc = LH.fromstring(html)
    fields: dict[str, str] = {}
    for td in doc.xpath("//td[contains(@class,'field-name')]"):
        label = (td.text_content() or "").strip()
        nxt = td.getnext()
        if nxt is not None:
            fields[label] = (nxt.text_content() or "").strip()
    return {
        "short_name": fields.get("Сокращенное наименование компании", ""),
        "full_name": fields.get("Полное наименование компании", ""),
        "inn": re.sub(r"\D", "", fields.get("ИНН", "")),
        "ogrn": re.sub(r"\D", "", fields.get("Номер Государственной регистрации (ОГРН)", "")),
        "region": fields.get("Место нахождения", ""),
    }
