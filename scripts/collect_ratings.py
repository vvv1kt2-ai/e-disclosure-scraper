"""Сбор рейтингов из реестра ЦБ по всем эмитентам рабочей таблицы.

ИНН берётся из столбца E; если пусто — из data/edisclosure_facts.json
(там ИНН, снятые с карточек e-disclosure).

Результат: data/ratings.json — снимок по номерам строк для текущей книги
    {"<строка>": {"row":..., "name":..., "inn":..., "old_rating":...,
                  "agencies":[{...}], "summary":"...",
                  "nearest_review":"2027-03-12", "status":"..."}}

Кэш по ИНН (data/ratings_cache.json) этот скрипт не трогает: его ведёт
update_table.py. Оба файла описаны в src/ratings_store.py.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import sys
import time
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import ratings_store as rs  # noqa: E402
from src.ratings_cbr import CbrRatings  # noqa: E402
from src.sheet_schema import COL_INN, COL_NAME, COL_RATING  # noqa: E402

WB = Path("ВДО отчетность Рабочая таблица.xlsx")
FACTS = Path("data/edisclosure_facts.json")
OUT = rs.SNAPSHOT_PATH


def digits(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return re.sub(r"\D", "", str(value))


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    wb = openpyxl.load_workbook(WB)
    ws = wb["Основной лист"]

    facts: dict[str, dict] = {}
    if FACTS.exists():
        facts = json.loads(FACTS.read_text(encoding="utf-8"))

    rows = []
    for r in range(2, ws.max_row + 1):
        name = ws.cell(r, COL_NAME).value
        if not name:
            continue
        inn = digits(ws.cell(r, COL_INN).value)
        if not inn:
            inn = digits((facts.get(str(r)) or {}).get("inn"))
        rows.append({
            "row": r,
            "name": str(name).strip(),
            "inn": inn,
            "old_rating": (ws.cell(r, COL_RATING).value or "").strip() if ws.cell(r, COL_RATING).value else "",
        })

    out: dict[str, dict] = {}
    today = dt.date.today()
    stats = {"ok": 0, "no_inn": 0, "empty": 0}

    with CbrRatings() as cbr:
        for i, t in enumerate(rows, 1):
            if not t["inn"]:
                out[str(t["row"])] = {**t, "agencies": [], "summary": "",
                                      "nearest_review": "", "status": "no_inn"}
                stats["no_inn"] += 1
                continue
            res = cbr.fetch(t["inn"])
            entry = rs.entry_from(res, checked=today)
            status = entry["status"]
            stats[status] += 1
            nearest = entry["nearest_review"]
            out[str(t["row"])] = {**t, **entry}
            print(f"{i:>3}/{len(rows)} r{t['row']:<4} {t['name'][:26]:<28} ИНН={t['inn']:<12} "
                  f"{entry['summary'][:70]:<72} пересмотр={nearest or '-'}")
            time.sleep(0.35)

    rs.save_snapshot(out)

    print(f"\nитого: {len(rows)} | с рейтингом: {stats['ok']} | "
          f"реестр пуст: {stats['empty']} | нет ИНН: {stats['no_inn']}")
    print(f"сохранено: {OUT}")


if __name__ == "__main__":
    main()
