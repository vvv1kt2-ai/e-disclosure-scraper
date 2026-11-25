"""Хранилище рейтингов ЦБ: кэш по ИНН и снимок по строкам.

Раньше оба артефакта писались в один `data/ratings.json`, но с разными схемами
ключей: `update_table.py` ключевал по ИНН, `collect_ratings.py` — по номеру
строки. Потребители (`build_outputs.py`, `compare_ratings.py`) ждут номер
строки, поэтому прогон «обновить таблицу → собрать выходные» падал или давал
тихо неверный лист рейтингов.

Теперь это два файла с явными контрактами:

    data/ratings_cache.json — кэш по ИНН, дописывается между прогонами и
        переживает сдвиг строк (привязка «строка → компания» ненадёжна).
        Поля: agencies, bond_agencies, level, summary, nearest_review,
        days_left, status, actions_total, checked.

    data/ratings.json — снимок отчёта по номерам строк для текущей книги.
        Поля: row, name, inn, old_rating + те же поля рейтинга, что в кэше.

Снимок остаётся на прежнем пути и в прежней схеме, поэтому
`build_outputs.py` и `compare_ratings.py` читают его без изменений.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

CACHE_PATH = Path("data/ratings_cache.json")
SNAPSHOT_PATH = Path("data/ratings.json")


def _agency(a: Any) -> dict:
    """AgencyRating → сериализуемая запись."""
    return {
        "agency": a.agency,
        "value": a.value,
        "outlook": a.outlook,
        "date": a.date.isoformat(),
        "review": a.review_date.isoformat(),
        "score": a.score,
    }


def entry_from(res: Any, checked: dt.date | None = None) -> dict:
    """Ответ реестра ЦБ (`IssuerRatings`) → запись кэша.

    Единственное место, где определяется форма записи: обе стороны (кэш и
    снимок) получают её отсюда, поэтому схемы не могут разойтись.
    """
    checked = checked or dt.date.today()
    nearest = res.nearest_review
    return {
        "agencies": [_agency(a) for a in res.agencies],
        "bond_agencies": [_agency(a) for a in res.bond_agencies],
        "level": res.level,
        "summary": res.summary(),
        "nearest_review": nearest.isoformat() if nearest else "",
        "days_left": (nearest - checked).days if nearest else None,
        "status": "ok" if res.effective else "empty",
        "actions_total": len(res.actions),
        "checked": checked.isoformat(),
    }


# ─────────────────────────── кэш по ИНН ────────────────────────────

def load_cache(path: Path | None = None) -> dict[str, dict]:
    """Прочитать кэш. Ключ — ИНН.

    Записи из старого смешанного файла (у них есть `row`) отбрасываются: это
    строки снимка, а не кэш. Дату проверки у них взять неоткуда, поэтому
    доверять их свежести нельзя — такие ИНН будут запрошены заново.
    """
    if not path:
        path = CACHE_PATH
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    dropped = [k for k, v in raw.items() if not isinstance(v, dict) or "row" in v]
    for key in dropped:
        del raw[key]
    if dropped:
        print(f"! в {path.name} было {len(dropped)} записей не в формате кэша — "
              f"пропущены, эти ИНН будут запрошены заново")
    return raw


def save_cache(cache: dict[str, dict], path: Path | None = None) -> Path:
    path = path or CACHE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


# ─────────────────────────── снимок по строкам ────────────────────────────

def load_snapshot(path: Path | None = None) -> dict[str, dict]:
    """Прочитать снимок. Ключ — номер строки, у каждой записи есть `row`.

    Если в файле оказались записи без `row` (их писал кэш), это ошибка
    формата: молча считать такой файл снимком нельзя.
    """
    if not path:
        path = SNAPSHOT_PATH
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    bad = [k for k, v in raw.items() if not isinstance(v, dict) or "row" not in v]
    if bad:
        raise RuntimeError(
            f"{path.name}: {len(bad)} записей без поля row — это кэш по ИНН, "
            f"а не снимок по строкам. Пересоберите снимок: "
            f"python scripts/collect_ratings.py")
    return raw


def save_snapshot(snapshot: dict[str, dict], path: Path | None = None) -> Path:
    path = path or SNAPSHOT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1), encoding="utf-8")
    return path
