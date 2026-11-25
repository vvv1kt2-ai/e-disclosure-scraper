"""Резолвинг ссылок e-disclosure для эмитентов из рабочей таблицы.

Читает «ВДО отчетность Рабочая таблица.xlsx» (лист «Основной лист»),
находит строки без ссылки в столбце F, ищет компанию на e-disclosure
и складывает кандидатов в data/links_candidates.json + отчёт для сверки.

Запуск:
    python scripts/resolve_links.py            # только строки без ссылки
    python scripts/resolve_links.py --all      # все строки (сверка текущих ссылок)
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.edisclosure_search import EdisclosureSearch  # noqa: E402
from src.sheet_schema import COL_INN, COL_LINK, COL_NAME, COL_RATING  # noqa: E402

WB = Path("ВДО отчетность Рабочая таблица.xlsx")
OUT = Path("data/links_candidates.json")

LEGAL = re.compile(r"\b(ОАО|ПАО|ЗАО|АО|ООО|НАО|ОДО|ГК|ГКП|МУП|ГУП|ФГУП|АОЗТ)\b", re.I)


def core_name(name: str) -> str:
    """Нормализованное ядро названия: без правовой формы, кавычек, регистра."""
    s = str(name).replace("«", '"').replace("»", '"')
    s = LEGAL.sub(" ", s)
    s = re.sub(r'["\u201c\u201d]', " ", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def score(query: str, candidate: str) -> float:
    q, c = core_name(query), core_name(candidate)
    if not q or not c:
        return 0.0
    if q == c:
        return 100.0
    if q in c or c in q:
        return 85.0
    # пословное совпадение
    qw, cw = set(q.split()), set(c.split())
    if qw and qw <= cw:
        return 80.0
    return 60.0 * SequenceMatcher(None, q, c).ratio()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="обрабатывать все строки")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    wb = openpyxl.load_workbook(WB)
    ws = wb["Основной лист"]

    targets: list[dict] = []
    for r in range(2, ws.max_row + 1):
        name = ws.cell(r, COL_NAME).value
        if not name:
            continue
        link = ws.cell(r, COL_LINK).hyperlink.target if ws.cell(r, COL_LINK).hyperlink else None
        if link and not args.all:
            continue
        targets.append({
            "row": r,
            "name": str(name).strip(),
            "inn": str(ws.cell(r, COL_INN).value).strip() if ws.cell(r, COL_INN).value else "",
            "current_link": link,
            "rating": ws.cell(r, COL_RATING).value,
        })
    if args.limit:
        targets = targets[: args.limit]

    print(f"к обработке: {len(targets)} строк")

    results: dict[str, dict] = {}
    if OUT.exists():
        results = json.loads(OUT.read_text(encoding="utf-8"))

    with EdisclosureSearch() as es:
        for i, t in enumerate(targets, 1):
            queries = [t["name"]]
            if t["inn"]:
                queries.append(re.sub(r"\D", "", t["inn"]))
            found: dict[int, dict] = {}
            for q in queries:
                if not q:
                    continue
                for item in es.search(q):
                    found.setdefault(item["id"], item)
            ranked = sorted(
                found.values(),
                key=lambda c: (-score(t["name"], c["name"]), -(c["doc_count"] or 0),
                               c["last_activity"]),
            )
            for c in ranked:
                c["score"] = round(score(t["name"], c["name"]), 1)
            t["candidates"] = ranked[:5]
            results[str(t["row"])] = t
            best = ranked[0] if ranked else None
            print(f"{i:>3}/{len(targets)} r{t['row']:<4} {t['name']:<26} -> "
                  f"{best['id'] if best else '-':<7} {best['name'][:34] if best else 'НЕ НАЙДЕНО':<36} "
                  f"score={best['score'] if best else 0}")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nсохранено: {OUT}")


if __name__ == "__main__":
    main()
