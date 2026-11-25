"""Сбор рейтингов из реестра ЦБ по всем эмитентам рабочей таблицы.

ИНН берётся из столбца E; если пусто — из data/edisclosure_facts.json
(там ИНН, снятые с карточек e-disclosure).

Результат: data/ratings.json
    {"<строка>": {"name":..., "inn":..., "agencies":[{...}],
                  "summary":"...", "nearest_review":"2027-03-12", "status":"..."}}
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

from src.ratings_cbr import CbrRatings  # noqa: E402

WB = Path("ВДО отчетность Рабочая таблица.xlsx")
FACTS = Path("data/edisclosure_facts.json")
OUT = Path("data/ratings.json")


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
        name = ws.cell(r, 3).value
        if not name:
            continue
        inn = digits(ws.cell(r, 5).value)
        if not inn:
            inn = digits((facts.get(str(r)) or {}).get("inn"))
        rows.append({
            "row": r,
            "name": str(name).strip(),
            "inn": inn,
            "old_rating": (ws.cell(r, 8).value or "").strip() if ws.cell(r, 8).value else "",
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
            agencies = [{
                "agency": a.agency, "value": a.value, "outlook": a.outlook,
                "date": a.date.isoformat(), "review": a.review_date.isoformat(),
                "score": a.score,
            } for a in res.agencies]
            bonds = [{
                "agency": a.agency, "value": a.value, "outlook": a.outlook,
                "date": a.date.isoformat(), "review": a.review_date.isoformat(),
                "score": a.score,
            } for a in res.bond_agencies]
            nearest = res.nearest_review.isoformat() if res.nearest_review else ""
            status = "ok" if res.effective else "empty"
            stats[status] += 1
            out[str(t["row"])] = {
                **t,
                "agencies": agencies,
                "bond_agencies": bonds,
                "level": res.level,
                "summary": res.summary(),
                "nearest_review": nearest,
                "days_left": (res.nearest_review - today).days if res.nearest_review else None,
                "status": status,
                "actions_total": len(res.actions),
            }
            print(f"{i:>3}/{len(rows)} r{t['row']:<4} {t['name'][:26]:<28} ИНН={t['inn']:<12} "
                  f"{res.summary()[:70]:<72} пересмотр={nearest or '-'}")
            time.sleep(0.35)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"\nитого: {len(rows)} | с рейтингом: {stats['ok']} | "
          f"реестр пуст: {stats['empty']} | нет ИНН: {stats['no_inn']}")
    print(f"сохранено: {OUT}")


if __name__ == "__main__":
    main()
