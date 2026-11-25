"""
e-disclosure.ru Scraper — точка входа.

Использование:
    # Двухфазное скачивание (основной режим)
    python main.py --period 6 --year 2026

    # Повторная проверка пропущенных
    python main.py --period 6 --year 2026 --missing-only

    # Распаковать скачанные архивы
    python main.py --unpack

    # Старый режим: все отчёты без фильтрации
    python main.py --all
    python main.py --count 5
    python main.py --count 5 --no-download

    # Просмотр списка URL
    python main.py --dry-run
"""

import argparse
import sys

from scraper import DisclosureScraper


def main() -> None:
    parser = argparse.ArgumentParser(description="e-disclosure.ru scraper")

    # Двухфазный режим
    parser.add_argument("--period", type=int, choices=[3, 6, 9, 12],
                        help="Целевой период: 3/6/9/12")
    parser.add_argument("--year", type=int,
                        help="Целевой год (например 2026)")
    parser.add_argument("--missing-only", action="store_true",
                        help="Только повторная проверка пропущенных из missing.csv")
    parser.add_argument("--limit", type=int,
                        help="Обработать только первые N компаний (для проверки прогона)")

    # Распаковка
    parser.add_argument("--unpack", action="store_true",
                        help="Распаковать архивы в downloads/")

    # Старый режим (all/count)
    parser.add_argument("--all", action="store_true",
                        help="Скачать все отчёты (старый режим)")
    parser.add_argument("--count", type=int,
                        help="Обработать N компаний (старый режим)")
    parser.add_argument("--no-download", action="store_true",
                        help="Без скачивания (только парсинг)")

    # Прочее
    parser.add_argument("--dry-run", action="store_true",
                        help="Показать список URL без обработки")
    parser.add_argument("--config", default="config.yaml",
                        help="Путь к конфигу")

    args = parser.parse_args()

    try:
        scraper = DisclosureScraper(config_path=args.config)
    except FileNotFoundError:
        print(f"ОШИБКА: Файл конфигурации '{args.config}' не найден")
        sys.exit(1)
    except Exception as e:
        print(f"ОШИБКА: Не удалось загрузить конфигурацию: {e}")
        sys.exit(1)

    # ── Dry run ──────────────────────────────────────────────────────
    if args.dry_run:
        urls = scraper.load_urls()
        print(f"\nВсего URL: {len(urls)}")
        print(f"{'-' * 60}")
        for i, u in enumerate(urls, 1):
            print(f"  {i:3d}. {u['name']}: {u['url']}")
        return

    # ── Unpack ───────────────────────────────────────────────────────
    if args.unpack:
        scraper.unpack_downloads()
        return

    # ── Двухфазный режим ─────────────────────────────────────────────
    if args.period and args.year:
        urls = scraper.load_urls()[:args.limit] if args.limit else None
        scraper.run(
            period=args.period,
            year=args.year,
            missing_only=args.missing_only,
            urls=urls,
        )
        # После скачивания — распаковка
        scraper.unpack_downloads()
        return

    # ── Старый режим ─────────────────────────────────────────────────
    if args.all:
        urls = scraper.load_urls()
    elif args.count:
        urls = scraper.load_urls()[:args.count]
    else:
        print("Укажите --period и --year для двухфазного режима")
        print("Или --all / --count N для старого режима")
        print("Пример: python main.py --period 6 --year 2026")
        return

    scraper.run_all(urls=urls, download_files=not args.no_download)


if __name__ == "__main__":
    main()
