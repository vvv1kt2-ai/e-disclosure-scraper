"""Колонки листа заданы в одном месте.

Индексы были числами в семи файлах. Тест ловит и расхождение с реальной книгой
(сдвинулась колонка), и возврат к числовым литералам в коде.
"""
from __future__ import annotations

import re
from pathlib import Path

import openpyxl
import pytest

from src import sheet_schema as sch

WB = Path("ВДО отчетность Рабочая таблица.xlsx")
FILES = [
    "src/issuer_registry.py",
    "scripts/build_outputs.py",
    "scripts/collect_edisclosure.py",
    "scripts/collect_ratings.py",
    "scripts/export_links_for_sheets.py",
    "scripts/resolve_links.py",
    "scripts/update_table.py",
]


def test_columns_are_distinct_and_ordered() -> None:
    cols = [sch.COL_NO, sch.COL_RESPONSIBLE, sch.COL_NAME, sch.COL_INN,
            sch.COL_LINK, sch.COL_INDUSTRY, sch.COL_RATING, sch.COL_REPORT_TYPE]
    assert len(set(cols)) == len(cols)
    assert cols == sorted(cols)


def test_card_url_shape() -> None:
    assert sch.card_url(34721) == (
        "https://www.e-disclosure.ru/portal/files.aspx?id=34721&type=3")


def test_no_numeric_column_literals_left() -> None:
    """Ни один файл не должен обращаться к колонке числом."""
    offenders = []
    for name in FILES:
        text = Path(name).read_text(encoding="utf-8")
        for match in re.finditer(r"\.cell\((\w+), (\d+)\)", text):
            offenders.append(f"{name}: {match.group(0)}")
    assert not offenders, "числовые индексы колонок: " + ", ".join(offenders)


@pytest.mark.skipif(not WB.exists(), reason="нет рабочей таблицы в проекте")
def test_columns_match_workbook_headers() -> None:
    ws = openpyxl.load_workbook(WB)[sch.SHEET_NAME]
    expected = {
        sch.COL_NAME: "эмитент",
        sch.COL_INN: "инн",
        sch.COL_LINK: "ссылк",
        sch.COL_INDUSTRY: "отрасл",
        sch.COL_RATING: "рейтинг",
        sch.COL_REPORT_TYPE: "отчетност",
    }
    for col, word in expected.items():
        header = str(ws.cell(1, col).value or "").lower()
        assert word in header, f"колонка {col}: заголовок {header!r} не содержит {word!r}"
