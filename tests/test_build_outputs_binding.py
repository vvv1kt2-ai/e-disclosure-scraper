"""Привязка фактов к строкам таблицы по имени эмитента.

`data/edisclosure_facts.json` собирается под конкретную разметку листа. После
вставки строк номера разъехались, и `build_outputs.py` писал карточку одной
компании в строку другой (Рольф — в «Л-старт»). Тесты фиксируют привязку по
имени и отказ от неоднозначных совпадений.
"""
from __future__ import annotations

import pytest

from scripts import build_outputs as bo


class FakeCell:
    def __init__(self, value) -> None:
        self.value = value


class FakeSheet:
    """Минимальная замена листа: только колонка C и max_row."""

    def __init__(self, names: dict[int, str]) -> None:
        self._names = names
        self.max_row = max(names) if names else 1

    def cell(self, row: int, col: int) -> FakeCell:
        assert col == 3, "привязка смотрит только на колонку C"
        return FakeCell(self._names.get(row))


def fact(name: str, status: str = "ok", link: str = "https://example.org/x") -> dict:
    return {"name": name, "status": status, "link": link}


def test_name_key_strips_legal_form_and_quotes() -> None:
    assert bo._name_key('ООО «ВИС ФИНАНС»') == "вис финанс"
    assert bo._name_key('АО "ПГК"') == "пгк"
    assert bo._name_key("  Рестор  ") == "рестор"


def test_fact_follows_name_not_stale_row() -> None:
    """Факт записан под строкой 10, в книге компания уже в строке 8."""
    ws = FakeSheet({8: "Рольф", 9: "Другая"})
    facts = {"10": fact("Рольф")}

    bound, unresolved = bo.bind_to_rows(facts, ws)

    assert list(bound) == [8]
    assert unresolved == []


def test_unmatched_name_is_reported_not_guessed() -> None:
    ws = FakeSheet({8: "Рольф"})
    facts = {"10": fact("Несуществующая")}

    bound, unresolved = bo.bind_to_rows(facts, ws)

    assert bound == {}
    assert unresolved == ["Несуществующая"]


def test_duplicate_names_are_ambiguous() -> None:
    ws = FakeSheet({5: "Ромашка", 6: "Ромашка"})
    facts = {"5": fact("Ромашка")}

    bound, unresolved = bo.bind_to_rows(facts, ws)

    assert bound == {}, "при двух одинаковых именах строку выбирает человек"
    assert unresolved == ["Ромашка"]


def test_marker_is_found_by_name_not_by_constant() -> None:
    ws = FakeSheet({124: "МСК Мобайл", 126: "ФАКУЛЬТАТИВ", 127: "ПГК"})

    assert bo.marker_row(ws) == 126


def test_marker_absent_returns_none() -> None:
    assert bo.marker_row(FakeSheet({5: "Ромашка"})) is None


def test_override_matches_shorter_table_name() -> None:
    """В таблице «ВИС», в ручном решении — «ВИС ФИНАНС»."""
    overrides = {bo._name_key(k): v for k, v in bo.OVERRIDES.items()}

    found = bo._pick("вис", overrides)

    assert found is not None and found[0] == 38241


def test_override_exact_match_wins() -> None:
    overrides = {bo._name_key(k): v for k, v in bo.OVERRIDES.items()}

    assert bo._pick("пгк", overrides)[0] == 34262
    assert bo._pick("рестор", overrides)[0] == 38419


def test_all_overrides_and_notes_are_name_keyed() -> None:
    assert all(isinstance(k, str) for k in bo.OVERRIDES)
    assert all(isinstance(k, str) for k in bo.NOT_FOUND_NOTE)
    assert not hasattr(bo, "MARKER_ROWS"), "номер строки маркера больше не константа"
    assert not hasattr(bo, "OPTIONAL_FROM")
