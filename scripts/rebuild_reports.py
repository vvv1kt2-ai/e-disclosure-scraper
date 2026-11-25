"""Пересборка отчётов, где фильтр взячил пояснения вместо отчётности.

Берёт список (компания, период, год), заново скачивает архив и распаковывает
его исправленным модулем `src.pdf_pick` (формы склеиваются, пояснения
отбрасываются). Старый PDF сохраняется рядом с суффиксом `.bad.pdf`.

Запуск:
    python scripts/rebuild_reports.py            # показать список
    python scripts/rebuild_reports.py --apply    # выполнить
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scraper import DisclosureScraper  # noqa: E402
from unpack import unpack_archive  # noqa: E402

# (компания, период в имени файла, год)
# Признак попадания в список: в архиве рядом с отчётом лежали пояснения
# ИЛИ отчётность была разложена по формам (Баланс/ОФР/ОДДС/ОИК).
TARGETS = [
    ("Энерготехсервис", "6мес", 2025),
    ("Энерготехсервис", "6мес", 2026),
    ("Энерготехсервис", "9мес", 2025),
    ("Энерготехсервис", "9мес", 2026),
    ("Кокс", "9мес", 2025),
    ("Кокс", "9мес", 2026),
    ("Автобан", "9мес", 2025),
    ("Автобан", "9мес", 2026),
    ("АйДи Коллект", "9мес", 2025),
    ("АйДи Коллект", "6мес", 2025),
    ("АйДи Коллект", "6мес", 2026),
    ("Органик парк", "6мес", 2026),
    ("АйДи Коллект", "6мес", 2026),
    ("Органик парк", "6мес", 2026),
    ("Регионспецтранс", "6мес", 2025),
    ("Регионспецтранс", "6мес", 2026),
    ("Регионспецтранс", "9мес", 2025),
    ("Регионспецтранс", "9мес", 2026),
    ("Плаза-Телеком", "6мес", 2025),
    ("Технология", "6мес", 2025),
]

PERIOD_NUM = {"3мес": 3, "6мес": 6, "9мес": 9, "год": 12}


def pdf_locations(name: str, period: str, year: int) -> list[Path]:
    """Где сейчас лежит PDF этого отчёта (downloads/ или downloads/archive/)."""
    stem = f"{name}_{period}_{year}"
    candidates = [Path("downloads") / f"{stem}.pdf"]
    candidates += sorted(Path("downloads/archive").glob(f"*/{stem}.pdf"))
    return [p for p in candidates if p.exists()]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    for name, period, year in TARGETS:
        found = pdf_locations(name, period, year)
        print(f"{name}_{period}_{year}: "
              + (", ".join(str(p) for p in found) if found else "PDF не найден"))

    if not args.apply:
        print("\nэто список. Для выполнения добавьте --apply")
        return

    sc = DisclosureScraper()
    urls = {u["name"]: u for u in sc.load_urls()}
    work = Path("tmp_rebuild")
    work.mkdir(exist_ok=True)

    with sync_playwright() as pw:
        browser, ctx, page = sc._create_browser(pw)
        for name, period, year in TARGETS:
            if name not in urls:
                print(f"[!] {name}: нет в urls.csv")
                continue
            print(f"\n=== {name} {period} {year}")

            report = sc._find_report(page, urls[name]["url"], PERIOD_NUM[period], year)
            if not report:
                print("  [!] отчёт не найден на сайте")
                continue

            archive = work / f"{sc._sanitize_filename(name)}_{period}_{year}.{report['ext']}"
            if not sc._download_file(page, report["file_url"], archive):
                continue

            res = unpack_archive(archive, work, delete_archive=True,
                                 log_file=Path("logs/unpack.log"))
            print(f"  распаковка: {res['status']} | {res['extracted']}")
            if res["status"] != "ok" or not res["extracted"]:
                print(f"  [!] не собрано: {res['error']}")
                continue

            new_pdf = work / res["extracted"][0]

            # старый файл сохраняем рядом, чтобы можно было сравнить
            for old in pdf_locations(name, period, year):
                bad = old.with_suffix(".bad.pdf")
                shutil.move(str(old), str(bad))
                print(f"  старый -> {bad}")
                shutil.copy2(new_pdf, old)
                print(f"  новый  -> {old} ({old.stat().st_size / 1024 / 1024:.1f} МБ)")
            new_pdf.unlink(missing_ok=True)

        browser.close()


if __name__ == "__main__":
    main()