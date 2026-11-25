"""Точечная правка xlsx: ссылки в столбец F без пересохранения книги.

Раньше этот код был в двух копиях и разошёлся по защите. Тесты фиксируют
поведение одной копии: ссылка появляется, стиль ячейки сохраняется, повторная
правка не плодит связи, лист находится независимо от порядка атрибутов в XML.
"""
from __future__ import annotations

import re
import shutil
import zipfile
from pathlib import Path

import openpyxl
import pytest
from openpyxl.styles import PatternFill

from src.xlsx_patch import patch_links

SHEET = "Лист1"
URL = "https://www.e-disclosure.ru/portal/files.aspx?id=34721&type=3"


def make_book(path: Path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = SHEET
    ws["A1"] = "Строка"
    ws["F1"] = "Ссылка"
    ws["A2"] = 2
    ws["C2"] = "СПМК"
    ws["F2"] = "пусто"
    ws["F2"].fill = PatternFill("solid", fgColor="FFF2CC")
    wb.save(path)
    return path


def hyperlink_count(path: Path) -> int:
    with zipfile.ZipFile(path) as zf:
        sheet = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
    return len(re.findall(r"<hyperlink ", sheet))


def test_link_is_written_and_style_kept(tmp_path: Path) -> None:
    src = make_book(tmp_path / "src.xlsx")
    dst = tmp_path / "dst.xlsx"

    out = patch_links(src, dst, SHEET, [(2, "СПМК", URL)])

    assert out == dst and dst.exists()
    wb = openpyxl.load_workbook(dst)
    cell = wb[SHEET]["F2"]
    assert "СПМК" in str(cell.value)
    assert cell.hyperlink is not None and cell.hyperlink.target == URL
    assert cell.fill.fgColor.rgb in ("00FFF2CC", "FFFFF2CC"), "стиль ячейки потерян"
    assert hyperlink_count(dst) == 1


def test_second_patch_updates_in_place(tmp_path: Path) -> None:
    src = make_book(tmp_path / "src.xlsx")
    first = tmp_path / "first.xlsx"
    second = tmp_path / "second.xlsx"

    patch_links(src, first, SHEET, [(2, "СПМК", URL)])
    patch_links(first, second, SHEET, [(2, "СПМК", URL + "&x=1")])

    wb = openpyxl.load_workbook(second)
    assert wb[SHEET]["F2"].hyperlink.target == URL + "&x=1"
    assert hyperlink_count(second) == 1, "гиперссылка продублирована"


def test_source_is_not_modified(tmp_path: Path) -> None:
    src = make_book(tmp_path / "src.xlsx")
    before = src.read_bytes()

    patch_links(src, tmp_path / "dst.xlsx", SHEET, [(2, "СПМК", URL)])

    assert src.read_bytes() == before


def test_unknown_sheet_raises_with_name(tmp_path: Path) -> None:
    src = make_book(tmp_path / "src.xlsx")

    with pytest.raises(RuntimeError, match="Нет такого листа"):
        patch_links(src, tmp_path / "dst.xlsx", "Нет такого листа", [(2, "СПМК", URL)])


def test_sheet_found_regardless_of_attribute_order(tmp_path: Path) -> None:
    """Книги из ONLYOFFICE/Google Sheets пишут r:id перед name."""
    src = make_book(tmp_path / "src.xlsx")
    reordered = tmp_path / "reordered.xlsx"

    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(reordered, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/workbook.xml":
                xml = data.decode("utf-8")

                def reorder(match: re.Match) -> str:
                    attrs = re.findall(r'[\w:]+="[^"]*"', match.group(1))
                    pairs = dict(a.split("=", 1) for a in attrs)
                    order = ["r:id", "sheetId", "state", "name", "xmlns:r"]
                    ordered = [f'{k}={pairs[k]}' for k in order if k in pairs]
                    return f'<sheet {" ".join(ordered)}/>'

                xml = re.sub(r"<sheet ([^>]*)/>", reorder, xml)
                assert 'r:id=' in xml and xml.index('r:id=') < xml.index('name=')
                data = xml.encode("utf-8")
            zout.writestr(item, data)

    out = patch_links(reordered, tmp_path / "dst.xlsx", SHEET, [(2, "СПМК", URL)])

    wb = openpyxl.load_workbook(out)
    assert wb[SHEET]["F2"].hyperlink.target == URL


def test_missing_relationship_raises_clear_error(tmp_path: Path) -> None:
    src = make_book(tmp_path / "src.xlsx")
    broken = tmp_path / "broken.xlsx"

    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(broken, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/_rels/workbook.xml.rels":
                data = re.sub(rb'<Relationship [^>]*worksheet[^>]*/>', b"", data)
            zout.writestr(item, data)

    with pytest.raises(RuntimeError, match="связь"):
        patch_links(broken, tmp_path / "dst.xlsx", SHEET, [(2, "СПМК", URL)])
