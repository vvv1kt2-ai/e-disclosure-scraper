"""Один проход по e-disclosure: ссылки + ИНН для рабочей таблицы.

Скрипт поднимает ОДИН браузер и делает в нём всю работу:
  1) строки без ссылки в столбце F — поиск компании + проверка ИНН по карточке;
  2) строки со ссылкой, но без ИНН — ИНН берётся с карточки.

Капча (antibot) решается один раз в окне браузера; cookies сохраняются в
data/edisclosure_state.json и переиспользуются в следующих запусках.

Результат: data/edisclosure_facts.json
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from difflib import SequenceMatcher
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.edisclosure_search import EdisclosureSearch  # noqa: E402
from src.sheet_schema import COL_INN, COL_LINK, COL_NAME, COL_RATING  # noqa: E402

WB = Path("ВДО отчетность Рабочая таблица.xlsx")
OUT = Path("data/edisclosure_facts.json")

LEGAL = re.compile(r"\b(ОАО|ПАО|ЗАО|АО|ООО|НАО|ОДО|ГК|ГКП|МУП|ГУП|ФГУП|АОЗТ)\b", re.I)


def core_name(name: str) -> str:
    s = str(name).replace("«", '"').replace("»", '"')
    s = LEGAL.sub(" ", s)
    s = re.sub(r'["\u201c\u201d]', " ", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def score(query: str, candidate: str) -> float:
    q, c = core_name(query), core_name(candidate)
    if not q or not c:
        return 0.0
    if q == c:
        return 100.0
    if q in c or c in q:
        return 85.0
    qw, cw = set(q.split()), set(c.split())
    if qw and qw <= cw:
        return 80.0
    return round(60.0 * SequenceMatcher(None, q, c).ratio(), 1)


def digits(value) -> str:
    """ИНН из ячейки Excel: число может прийти как 5607019523.0."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return re.sub(r"\D", "", str(value))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=str, default="", help="номера строк через запятую")
    ap.add_argument("--verify-top", type=int, default=4, help="сколько кандидатов проверять по ИНН")
    ap.add_argument("--no-cache", action="store_true", help="не использовать кэш поиска")
    args = ap.parse_args()
    use_cache = not args.no_cache

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    wb = openpyxl.load_workbook(WB)
    ws = wb["Основной лист"]

    rows: list[dict] = []
    for r in range(2, ws.max_row + 1):
        name = ws.cell(r, COL_NAME).value
        if not name:
            continue
        link = ws.cell(r, COL_LINK).hyperlink.target if ws.cell(r, COL_LINK).hyperlink else None
        cid = None
        if link:
            m = re.search(r"id=(\d+)", link)
            cid = int(m.group(1)) if m else None
        rows.append({
            "row": r,
            "name": str(name).strip(),
            "inn": digits(ws.cell(r, COL_INN).value),
            "link": link,
            "company_id": cid,
            "rating_cell": ws.cell(r, COL_RATING).value,
        })
    if args.rows:
        keep = {int(x) for x in args.rows.split(",") if x.strip()}
        rows = [x for x in rows if x["row"] in keep]

    need_link = [x for x in rows if not x["company_id"]]
    need_inn = [x for x in rows if x["company_id"] and not x["inn"]]
    print(f"без ссылки: {len(need_link)} | без ИНН (ссылка есть): {len(need_inn)}")

    facts: dict[str, dict] = {}
    if OUT.exists():
        facts = json.loads(OUT.read_text(encoding="utf-8"))

    with EdisclosureSearch() as es:
        # ---- 1. ИНН по уже известным ссылкам ----
        for i, t in enumerate(need_inn, 1):
            info = es.company_info(t["company_id"])
            t.update({"inn": info.get("inn", ""), "card_name": info.get("short_name", ""),
                      "status": "ok" if info.get("inn") else "no_card"})
            facts[str(t["row"])] = t
            print(f"[ИНН {i}/{len(need_inn)}] r{t['row']:<4} {t['name']:<26} "
                  f"id={t['company_id']:<7} ИНН={t['inn'] or '-':<12} {t['card_name'][:30]}")
            time.sleep(0.8)

        # ---- 2. Поиск компаний без ссылки ----
        for i, t in enumerate(need_link, 1):
            queries = [t["name"]]
            if t["inn"]:
                queries.append(t["inn"])
            found: dict[int, dict] = {}
            for q in queries:
                for item in es.search(q, use_cache=use_cache):
                    found.setdefault(item["id"], item)
                time.sleep(0.5)
            ranked = sorted(found.values(),
                            key=lambda c: (-score(t["name"], c["name"]),
                                           -(c["doc_count"] or 0), c["last_activity"]))
            for c in ranked:
                c["score"] = score(t["name"], c["name"])

            # проверяем ИНН у верхних кандидатов
            verified = []
            for c in ranked[: args.verify_top]:
                info = es.company_info(c["id"])
                c["card_inn"] = info.get("inn", "")
                c["card_name"] = info.get("short_name", "")
                verified.append(c)
                time.sleep(0.8)

            chosen = None
            if t["inn"]:
                for c in verified:
                    if c.get("card_inn") == t["inn"]:
                        chosen = c
                        break
            if chosen is None and not t["inn"]:
                # ИНН неизвестен — берём лучшего по названию среди «живых» карточек
                alive = [c for c in verified if c.get("card_inn")]
                if alive:
                    chosen = alive[0]

            t["candidates"] = verified or ranked[: args.verify_top]
            if chosen:
                t.update({
                    "company_id": chosen["id"],
                    "link": chosen["url"],
                    "card_name": chosen.get("card_name", ""),
                    "status": "ok" if t["inn"] else "needs_review",
                })
                if not t["inn"]:
                    t["inn"] = chosen.get("card_inn", "")
            else:
                t["status"] = "not_found"

            facts[str(t["row"])] = t
            mark = {"ok": "OK", "needs_review": "??", "not_found": "--"}[t["status"]]
            print(f"[{i}/{len(need_link)}] {mark} r{t['row']:<4} {t['name']:<26} -> "
                  f"{t.get('company_id') or '-':<7} {t.get('card_name','')[:34]:<36} "
                  f"ИНН={t.get('inn','') or '-'}")
            if t["status"] != "ok":
                for c in t["candidates"][:4]:
                    print(f"        кандидат {c['id']:<7} {c['name'][:40]:<42} "
                          f"ИНН={c.get('card_inn','') or '-':<12} s={c['score']} "
                          f"last={c['last_activity']}")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(facts, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nсохранено: {OUT}")


if __name__ == "__main__":
    main()
