"""Аудит уже распакованных отчётов: найти случаи, где выбран не тот PDF.

Читает logs/unpack.log (в нём записаны все отброшенные файлы) и отмечает
архивы, где:
  * среди отброшенных были пояснения/ПЗ/приложения, а выбранный файл крупнее
    или сопоставим — то есть отчётность могли подменить пояснениями;
  * архив разложен по формам (Баланс/ОФР/ОДДС/ОИК), и выбран один крупный файл.

Пишет data/unpack_audit.csv и печатает сводку.
"""
from __future__ import annotations

import csv
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.pdf_pick import NEGATIVE, POSITIVE  # noqa: E402

LOG = Path("logs/unpack.log")
OUT = Path("data/unpack_audit.csv")

FORM_RE = [
    (re.compile(r"баланс", re.I), "balance"),
    (re.compile(r"финансов\w* результат", re.I), "pnl"),
    (re.compile(r"(?<![а-яёa-z0-9])офр(?![а-яёa-z0-9])", re.I), "pnl"),
    (re.compile(r"движени\w* денежн", re.I), "cashflow"),
    (re.compile(r"(?<![а-яёa-z0-9])оддс(?![а-яёa-z0-9])", re.I), "cashflow"),
    (re.compile(r"изменени\w* капитал", re.I), "equity"),
    (re.compile(r"(?<![а-яёa-z0-9])оик(?![а-яёa-z0-9])", re.I), "equity"),
]


def role_of(name: str) -> str:
    for pattern, role in NEGATIVE:
        if pattern.search(name):
            return f"{role}!"
    for pattern, role in POSITIVE:
        if pattern.search(name):
            return role
    return "other"


def form_of(name: str) -> str | None:
    for pattern, role in FORM_RE:
        if pattern.search(name):
            return role
    return None


def main() -> None:
    text = LOG.read_text(encoding="utf-8", errors="replace")
    blocks = re.split(r"\n(?=\[20\d\d-)", text)

    # по одному архиву может быть несколько записей (пересборки) — берём последнюю
    latest: dict[str, dict] = {}
    for block in blocks:
        lines = [l.rstrip() for l in block.strip().split("\n") if l.strip()]
        if not lines or not lines[0].startswith("["):
            continue
        m = re.match(r"\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] (\S+)", lines[0])
        if not m:
            continue
        archive, stamp = m.group(2), m.group(1)

        ok = re.search(r"\[OK\] (.+?) \((\d+) КБ\)", block)
        if not ok:
            continue
        result_name, result_kb = ok.group(1), int(ok.group(2))

        skipped = [l.split(": ", 1)[1] for l in lines
                   if "PDF (не выбран):" in l or re.search(r"\] (notes|appendix|audit|reference|balance|pnl|cashflow|equity|full|other): ", l)]

        forms = {form_of(s) for s in skipped if form_of(s)}
        notes = [s for s in skipped if role_of(s) in ("notes!", "appendix!", "audit!")]
        new_format = "Состав:" in block      # новая версия пишет роли явно

        reason = []
        if new_format:
            # новые записи доверяем: там видно, что именно взято
            if re.search(r"\[skip\] (notes|appendix|audit|reference)", block):
                reason.append("пояснения отброшены (ок)")
            reason = [r for r in reason if "ок" not in r]
        else:
            if len(forms) >= 2:
                reason.append(f"разложен по формам ({len(forms)} шт.)")
            if notes and len(forms) < 2:
                reason.append(f"рядом пояснения/приложения ({len(notes)})")
            if not skipped and re.search(r"_2\.pdf$", result_name):
                reason.append("дубль имени")

        latest[archive] = {
            "архив": archive,
            "результат": result_name,
            "КБ": result_kb,
            "форм_отброшено": len(forms),
            "пояснений_отброшено": len(notes),
            "подозрение": "; ".join(reason),
            "запись": stamp,
        }

    rows = list(latest.values())

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()), delimiter=";")
        w.writeheader()
        w.writerows(rows)

    suspects = [r for r in rows if r["подозрение"]]
    print(f"разобрано архивов: {len(rows)}")
    print(f"подозрительных: {len(suspects)}")
    for r in suspects:
        print(f"  {r['архив']:<44} {r['КБ']:>6} КБ | {r['подозрение']}")
    print(f"\nсохранено: {OUT}")


if __name__ == "__main__":
    main()