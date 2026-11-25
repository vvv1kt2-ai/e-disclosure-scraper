"""Сверка рейтингов: что в таблице (столбец H) и что в реестре ЦБ.

Пишет data/ratings_review.csv и печатает сводку:
  * расхождение значения/прогноза;
  * рейтинг в таблице есть, в реестре действующего нет (отозван);
  * в таблице пусто, в реестре есть;
  * пересмотр в ближайшие 90 дней.
"""
from __future__ import annotations

import csv
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import ratings_store as rs  # noqa: E402

RATINGS = rs.SNAPSHOT_PATH
OUT = Path("data/ratings_review.csv")

# «BBB-», «BB.ru», «ruB+», «A|ru|», «(RU)» — берём только код и знак
CODE_RE = re.compile(r"(?<![A-Za-zА-Яа-я])(AAA|AA|A|BBB|BB|B|CCC|CC|C|D)([+-]?)(?![A-Za-zА-Яа-я])",
                     re.I)
OUTLOOK = {"стаб": "стаб", "нег": "нег", "поз": "поз", "разв": "разв",
           "STA": "стаб", "NEG": "нег", "POS": "поз", "DEV": "разв"}
AGENCIES = {"эксперт": "Эксперт РА", "акра": "АКРА", "нкр": "НКР", "нра": "НРА"}


def norm_code(text: str) -> str:
    t = (text or "").replace("В", "B").replace("в", "b")
    if re.search(r"\bNR\b", t, re.I):
        return ""
    # убираем приставки/суффиксы национальной шкалы: ruB+, BB.ru, A+|ru|, (RU)
    t = re.sub(r"\(RU\)|\(ru\)|\|ru\||\.ru\b|\.RU\b", " ", t, flags=re.I)
    t = re.sub(r"\bru\s*", " ", t, flags=re.I)
    m = re.search(r"(AAA|AA|A|BBB|BB|B|CCC|CC|C|D)([+-]?)", t, re.I)
    return (m.group(1) + (m.group(2) or "")).upper() if m else ""


def norm_outlook(text: str) -> str:
    low = (text or "").lower()
    for key, val in OUTLOOK.items():
        if key.lower() in low:
            return val
    return ""


def agency_of(text: str) -> str:
    low = (text or "").lower()
    for key, val in AGENCIES.items():
        if key in low:
            return val
    return ""


def best(agencies: list[dict]) -> dict | None:
    return max(agencies, key=lambda a: a["score"]) if agencies else None


def main() -> None:
    data = rs.load_snapshot()
    if not data:
        sys.exit(f"нет снимка рейтингов {RATINGS} — сначала: python scripts/collect_ratings.py")
    rows = []

    for key, t in sorted(data.items(), key=lambda kv: int(kv[0])):
        old_text = (t.get("old_rating") or "").strip()
        old_code, old_out, old_ag = norm_code(old_text), norm_outlook(old_text), agency_of(old_text)

        agencies = t.get("agencies") or t.get("bond_agencies") or []
        b = best(agencies)
        new_code = norm_code(b["value"]) if b else ""
        new_out = b["outlook"] if b else ""
        new_ag = b["agency"] if b else ""

        if not old_code and new_code:
            verdict = "в таблице не было — в реестре есть"
        elif old_code and not new_code:
            verdict = "в таблице есть — в реестре действующего нет"
        elif old_code and new_code and old_code != new_code:
            verdict = f"значение: {old_code} → {new_code}"
        elif old_code and new_code and old_out and new_out and old_out != new_out:
            verdict = f"прогноз: {old_out} → {new_out}"
        elif old_code and new_code:
            verdict = "совпадает"
        else:
            verdict = "нет данных"

        note = ""
        if old_ag and new_ag and old_ag != new_ag:
            note = f"агентство: {old_ag} → {new_ag}"
        if not t.get("agencies") and t.get("bond_agencies"):
            note = (note + "; " if note else "") + "рейтинг выпуска, не эмитента"

        nearest = t.get("nearest_review") or ""
        days = t.get("days_left")
        flag = "пересмотр ≤ 90 дней" if days is not None and days <= 90 else ""

        rows.append({
            "строка": t["row"],
            "эмитент": t["name"],
            "ИНН": t["inn"],
            "в таблице": old_text,
            "в реестре ЦБ": t.get("summary", ""),
            "уровень": t.get("level", ""),
            "пересмотр": nearest,
            "дней": days if days is not None else "",
            "вердикт": verdict,
            "примечание": note,
            "флаг": flag,
        })

    with OUT.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()), delimiter=";")
        w.writeheader()
        w.writerows(rows)

    def cnt(pred):
        return sum(1 for r in rows if pred(r))

    print(f"всего эмитентов: {len(rows)}")
    print(f"  совпадает:                       {cnt(lambda r: r['вердикт'] == 'совпадает')}")
    print(f"  значение изменилось:             {cnt(lambda r: r['вердикт'].startswith('значение'))}")
    print(f"  прогноз изменился:               {cnt(lambda r: r['вердикт'].startswith('прогноз'))}")
    print(f"  в таблице не было:               {cnt(lambda r: r['вердикт'].startswith('в таблице не было'))}")
    print(f"  в таблице есть, в реестре нет:   {cnt(lambda r: r['вердикт'].startswith('в таблице есть'))}")
    print(f"  нет данных:                      {cnt(lambda r: r['вердикт'] == 'нет данных')}")
    print(f"  пересмотр ≤ 90 дней:             {cnt(lambda r: bool(r['флаг']))}")
    print(f"\nсохранено: {OUT}")

    def block(title, pred, fmt):
        print(f"\n{title}")
        for r in rows:
            if pred(r):
                print("  " + fmt(r))

    block("значение изменилось:", lambda r: r["вердикт"].startswith("значение"),
          lambda r: f"r{r['строка']:<4} {r['эмитент'][:26]:<28} {r['вердикт']:<26} | {r['в реестре ЦБ'][:58]}")
    block("прогноз изменился:", lambda r: r["вердикт"].startswith("прогноз"),
          lambda r: f"r{r['строка']:<4} {r['эмитент'][:26]:<28} {r['вердикт']:<26} | {r['в реестре ЦБ'][:58]}")
    block("в таблице есть, в реестре действующего нет:", lambda r: r["вердикт"].startswith("в таблице есть"),
          lambda r: f"r{r['строка']:<4} {r['эмитент'][:26]:<28} {r['в таблице'][:34]}")
    block("пересмотр в ближайшие 90 дней:", lambda r: bool(r["флаг"]),
          lambda r: f"r{r['строка']:<4} {r['эмитент'][:26]:<28} {r['пересмотр']} ({r['дней']} дн.) "
                    f"{r['в реестре ЦБ'][:44]}")


if __name__ == "__main__":
    main()
