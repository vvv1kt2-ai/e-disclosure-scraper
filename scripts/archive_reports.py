"""Архивация скачанной отчётности (по умолчанию — только показывает план).

Примеры:
    python scripts/archive_reports.py                     # план, ничего не двигает
    python scripts/archive_reports.py --apply             # разложить по папкам периодов
    python scripts/archive_reports.py --apply --mode zip  # собрать zip по периодам
    python scripts/archive_reports.py --apply --mode external --dest "D:/archive-vdo"

Раскладка by-period:
    downloads/<эмитент>_<период>_<год>.pdf  ->  downloads/archive/<период>_<год>/...

Текущий (самый свежий) период остаётся в downloads/ — с ним работают скрипты.
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import os
import re
import shutil
import zipfile
from pathlib import Path

DOWNLOADS = Path("downloads")
ARCHIVE = DOWNLOADS / "archive"
MANIFEST = Path("data/reports_manifest.csv")

PERIOD_RE = re.compile(r"_(3мес|6мес|9мес|год)_(\d{4})\.pdf$", re.I)


def period_key(filename: str) -> str:
    m = PERIOD_RE.search(filename)
    return f"{m.group(1).lower()}_{m.group(2)}" if m else "без_периода"


def collect() -> list[Path]:
    return sorted(p for p in DOWNLOADS.iterdir()
                  if p.is_file() and p.suffix.lower() in (".pdf", ".zip", ".rar"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="выполнить (без флага — только план)")
    ap.add_argument("--mode", choices=["by-period", "zip", "external"], default="by-period")
    ap.add_argument("--dest", default="", help="каталог для режима external")
    ap.add_argument("--keep-current", default="",
                    help="периоды через запятую, которые оставить на месте")
    args = ap.parse_args()

    keep = {k.strip() for k in args.keep_current.split(",") if k.strip()}

    files = collect()
    if not files:
        print("в downloads/ нет файлов")
        return

    groups: dict[str, list[Path]] = collections.defaultdict(list)
    for f in files:
        groups[period_key(f.name)].append(f)

    total = sum(f.stat().st_size for f in files)
    print(f"файлов: {len(files)}, объём: {total / 1024 / 1024:.0f} МБ")
    for key in sorted(groups, key=lambda k: (-len(groups[k]), k)):
        size = sum(f.stat().st_size for f in groups[key]) / 1024 / 1024
        mark = " (остаётся)" if key in keep else ""
        print(f"  {key:<14} {len(groups[key]):>4} файлов  {size:>7.1f} МБ{mark}")

    if not args.apply:
        print("\nэто план. Для выполнения добавьте --apply")
        return

    moved = 0
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for key, items in groups.items():
        if key in keep:
            continue
        if args.mode == "by-period":
            target_dir = ARCHIVE / key
            target_dir.mkdir(parents=True, exist_ok=True)
            for f in items:
                shutil.move(str(f), str(target_dir / f.name))
                moved += 1
                rows.append([f.name, key, f"{target_dir / f.name}",
                             dt.date.today().isoformat()])
        elif args.mode == "zip":
            ARCHIVE.mkdir(parents=True, exist_ok=True)
            zp = ARCHIVE / f"{key}.zip"
            with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
                for f in items:
                    z.write(f, arcname=f.name)
            for f in items:
                f.unlink()
                moved += 1
                rows.append([f.name, key, str(zp), dt.date.today().isoformat()])
        elif args.mode == "external":
            if not args.dest:
                raise SystemExit("для --mode external нужен --dest")
            target_dir = Path(args.dest) / key
            target_dir.mkdir(parents=True, exist_ok=True)
            for f in items:
                shutil.move(str(f), str(target_dir / f.name))
                moved += 1
                rows.append([f.name, key, f"{target_dir / f.name}",
                             dt.date.today().isoformat()])

    # манифест ведём накопительно: дописываем, а не перезаписываем
    new_file = not MANIFEST.exists()
    with MANIFEST.open("a", encoding="utf-8-sig" if new_file else "utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter=";")
        if new_file:
            w.writerow(["файл", "период", "куда", "дата"])
        w.writerows(rows)

    print(f"\nперемещено/упаковано: {moved}")
    print(f"манифест: {MANIFEST}")


if __name__ == "__main__":
    main()
