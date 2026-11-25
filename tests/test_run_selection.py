"""Выбор компаний для прогона: `--missing-only` и `--limit` вместе.

Раньше `main.py` при `--limit` подставлял полный список URL, из-за чего
`run()` не вызывал `load_urls_missing_only` и флаг `--missing-only` молча
игнорировался.
"""
from __future__ import annotations

import scraper


def make_scraper(all_urls: list[dict], missing: list[dict]) -> scraper.DisclosureScraper:
    """Экземпляр без браузера: подменяем только загрузчики списков."""
    obj = object.__new__(scraper.DisclosureScraper)
    obj.load_urls = lambda: list(all_urls)
    obj.load_urls_missing_only = lambda period, year: list(missing)
    return obj


ALL = [{"name": f"Компания{i}", "url": f"u{i}"} for i in range(10)]
MISSING = [{"name": "Пропуск1", "url": "m1"}, {"name": "Пропуск2", "url": "m2"}]


def test_full_list_without_flags() -> None:
    sc = make_scraper(ALL, MISSING)
    assert len(sc._select_urls(9, 2026)) == 10


def test_missing_only_uses_missing_list() -> None:
    sc = make_scraper(ALL, MISSING)
    urls = sc._select_urls(9, 2026, missing_only=True)
    assert [u["name"] for u in urls] == ["Пропуск1", "Пропуск2"]


def test_limit_truncates_full_list() -> None:
    sc = make_scraper(ALL, MISSING)
    assert len(sc._select_urls(9, 2026, limit=3)) == 3


def test_limit_applies_after_missing_filter() -> None:
    """Главный случай: ограничение режет пропущенных, а не всю таблицу."""
    sc = make_scraper(ALL, MISSING)
    urls = sc._select_urls(9, 2026, missing_only=True, limit=1)
    assert [u["name"] for u in urls] == ["Пропуск1"]


def test_limit_larger_than_list_is_harmless() -> None:
    sc = make_scraper(ALL, MISSING)
    assert len(sc._select_urls(9, 2026, limit=99)) == 10
