"""Режимы рейтингов: `--no-ratings` не должен ходить в сеть.

Раньше ИНН, отсутствовавший в кэше, всё равно ставился в очередь на запрос —
флаг «только из кэша» этого не отменял.
"""
from __future__ import annotations

import datetime as dt

import pytest

from scripts import update_table as ut
from src import ratings_store as rs
from src.ratings_cbr import AgencyRating, IssuerRatings

ROWS = [
    {"name": "С кэшем", "inn": "1111111111"},
    {"name": "Без кэша", "inn": "2222222222"},
    {"name": "Без ИНН", "inn": ""},
]


def entry(summary: str, checked: str) -> dict:
    return {"status": "ok", "summary": summary, "nearest_review": "", "checked": checked}


class FakeCbr:
    """Подмена реестра ЦБ: считает вызовы, ничего не запрашивает."""

    calls: list[str] = []

    def __init__(self, *args, **kwargs) -> None:
        pass

    def __enter__(self) -> "FakeCbr":
        return self

    def __exit__(self, *exc) -> bool:
        return False

    def fetch(self, inn: str) -> IssuerRatings:
        FakeCbr.calls.append(inn)
        res = IssuerRatings(inn=inn)
        res.agencies = [AgencyRating("АКРА", "A(RU)", "стаб",
                                     dt.date(2026, 1, 1), dt.date(2027, 3, 1), 80)]
        return res


class ExplodingCbr:
    def __init__(self, *args, **kwargs) -> None:
        raise AssertionError("запрос в ЦБ при --no-ratings")


@pytest.fixture(autouse=True)
def cache_file(tmp_path, monkeypatch):
    path = tmp_path / "ratings_cache.json"
    monkeypatch.setattr(rs, "CACHE_PATH", path)
    FakeCbr.calls = []
    return path


def test_no_ratings_never_touches_network(monkeypatch) -> None:
    rs.save_cache({"1111111111": entry("из кэша", "2020-01-01")})
    monkeypatch.setattr(ut, "CbrRatings", ExplodingCbr)

    result = ut.collect_ratings(ROWS, refresh=False)

    assert result["С кэшем"]["summary"] == "из кэша", "старый кэш должен использоваться"
    assert result["Без кэша"]["status"] == "not_checked"
    assert result["Без ИНН"]["status"] == "no_inn"


def test_no_ratings_keeps_cache_file_untouched(monkeypatch) -> None:
    rs.save_cache({"1111111111": entry("из кэша", "2020-01-01")})
    before = rs.CACHE_PATH.read_text(encoding="utf-8")
    monkeypatch.setattr(ut, "CbrRatings", ExplodingCbr)

    ut.collect_ratings(ROWS, refresh=False)

    assert rs.CACHE_PATH.read_text(encoding="utf-8") == before


def test_fresh_cache_is_not_refetched(monkeypatch) -> None:
    today = dt.date.today().isoformat()
    rs.save_cache({"1111111111": entry("сегодня", today)})
    monkeypatch.setattr(ut, "CbrRatings", FakeCbr)

    result = ut.collect_ratings([ROWS[0]], refresh=True)

    assert FakeCbr.calls == [], "свежий кэш не должен запрашиваться"
    assert result["С кэшем"]["summary"] == "сегодня"


def test_stale_cache_is_refetched(monkeypatch) -> None:
    rs.save_cache({"1111111111": entry("позавчера", "2020-01-01")})
    monkeypatch.setattr(ut, "CbrRatings", FakeCbr)

    result = ut.collect_ratings([ROWS[0]], refresh=True)

    assert FakeCbr.calls == ["1111111111"]
    assert "АКРА" in result["С кэшем"]["summary"]
    saved = rs.load_cache()
    assert saved["1111111111"]["checked"] == dt.date.today().isoformat()


def test_force_refetches_even_fresh(monkeypatch) -> None:
    today = dt.date.today().isoformat()
    rs.save_cache({"1111111111": entry("сегодня", today)})
    monkeypatch.setattr(ut, "CbrRatings", FakeCbr)

    ut.collect_ratings([ROWS[0]], refresh=True, force=True)

    assert FakeCbr.calls == ["1111111111"]


def test_unknown_inn_is_fetched_once(monkeypatch) -> None:
    monkeypatch.setattr(ut, "CbrRatings", FakeCbr)

    result = ut.collect_ratings(ROWS, refresh=True)

    assert FakeCbr.calls == ["1111111111", "2222222222"]
    assert result["Без кэша"]["status"] == "ok"
