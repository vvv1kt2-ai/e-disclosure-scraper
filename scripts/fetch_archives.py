"""Скачать архивы конкретных компаний (для разбора фильтра PDF).

Пишет в tmp_recheck/ и НЕ трогает downloads/ и state.json.
Запуск: python scripts/fetch_archives.py "Энерготехсервис" "Кокс" --period 9 --year 2026
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scraper import DisclosureScraper  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

OUT = Path("tmp_recheck")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="+")
    ap.add_argument("--period", type=int, default=9)
    ap.add_argument("--year", type=int, default=2026)
    ap.add_argument("--limit-years", type=int, default=2, help="сколько лет назад (включая целевой)")
    args = ap.parse_args()

    OUT.mkdir(exist_ok=True)
    sc = DisclosureScraper()
    urls = {u["name"]: u for u in sc.load_urls()}

    with sync_playwright() as pw:
        browser, ctx, page = sc._create_browser(pw)
        for name in args.names:
            if name not in urls:
                print(f"[!] {name}: нет в urls.csv")
                continue
            for dy in range(args.limit_years):
                year = args.year - dy
                report = sc._find_report(page, urls[name]["url"], args.period, year)
                if not report:
                    print(f"[{name} {args.period}мес {year}] отчёта нет")
                    continue
                ext = report["ext"]
                target = OUT / f"{sc._sanitize_filename(name)}_{args.period}мес_{year}.{ext}"
                print(f"[{name} {args.period}мес {year}] {ext} -> {target.name}")
                sc._download_file(page, report["file_url"], target)
        browser.close()


if __name__ == "__main__":
    main()