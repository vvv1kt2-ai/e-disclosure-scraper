"""Дописать в missing.csv дефектные архивы из data/needs_review.csv.

Зачем
-----
`main.py --period N --year Y` пишет в `missing.csv` только тех, у кого отчёта
нет на странице. Третий случай в этот список не попадал: отчёт опубликован,
но архив дефектный — внутри только пояснения или формы в XLSX. Такой архив
остаётся в `downloads/` со статусом `needs_review`, и список расходился
с реальностью (пример: «Спектр» за 9 мес 2025).

Скрипт читает `data/needs_review.csv` и дописывает в `missing.csv` тех, у кого
нет PDF за указанный период. Записи с пометкой «факультатив» пропускаются.
Повторный запуск ничего не дублирует.

Использование:
    python scripts/sync_missing.py
    python scripts/sync_missing.py --dry-run
"""
from __future__ import annotations

import argparse
import csv
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MISSING = ROOT / "missing.csv"
REVIEW = ROOT / "data" / "needs_review.csv"
DOWNLOADS = ROOT / "downloads"

FIELDS = ["компания", "инн", "url", "период", "год", "причина"]
SKIP_MARKERS = ("факультатив",)


def load_missing() -> list[dict]:
    if not MISSING.exists():
        return []
    with MISSING.open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def has_pdf(name: str, period: str, year: str) -> bool:
    tag = f"_{period}мес_{year}.pdf"
    return any(p.name.endswith(tag) and p.name.startswith(name)
               for p in DOWNLOADS.glob(f"*{tag}"))


def parse_period(text: str) -> tuple[str, str] | None:
    m = re.search(r"(\d+)\s*мес.*?(\d{4})", text)
    return (m.group(1), m.group(2)) if m else None


def inn_for(name: str) -> str:
    import sys

    sys.path.insert(0, str(ROOT))
    from src import issuer_registry as reg

    return reg.get(reg.load(), name).get("inn", "")


def url_for(name: str) -> str:
    urls = ROOT / "urls.csv"
    if not urls.exists():
        return ""
    with urls.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["name"].strip() == name:
                return row["url"].strip()
    return ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if not REVIEW.exists():
        print("дефектных архивов не зафиксировано: data/needs_review.csv отсутствует")
        return

    missing = load_missing()
    known = {(r["компания"].strip(), r["период"], r["год"]) for r in missing}
    added: list[dict] = []

    with REVIEW.open(encoding="utf-8-sig") as f:
        for row in csv.DictReader(f, delimiter=";"):
            name = row["эмитент"].strip()
            reason = row["причина"].strip()
            if any(mark in reason.lower() for mark in SKIP_MARKERS):
                continue
            parsed = parse_period(row.get("период", ""))
            if not parsed:
                continue
            period, year = parsed
            if (name, period, year) in known:
                continue
            if has_pdf(name, period, year):
                continue
            added.append({"компания": name, "инн": inn_for(name), "url": url_for(name),
                          "период": period, "год": year, "причина": reason})

    print(f"дефектных архивов к добавлению: {len(added)}")
    for r in added:
        print(f"  + {r['компания'][:32]:<34} {r['период']}мес {r['год']} — {r['причина'][:52]}")

    if args.dry_run or not added:
        return

    with MISSING.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(missing + added)
    print(f"всего в missing.csv: {len(missing) + len(added)}")


if __name__ == "__main__":
    main()
