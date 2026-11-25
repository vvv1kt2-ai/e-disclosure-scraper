"""Unit tests for ids_loader."""
from pathlib import Path

import pytest

from src.ids_loader import load_ids


def test_load_plain_text(tmp_path: Path):
    path = tmp_path / "ids.txt"
    path.write_text("39386\n\n12345\n# comment\n67890\n", encoding="utf-8")
    assert load_ids(path) == [39386, 12345, 67890]


def test_load_csv_id_column(tmp_path: Path):
    path = tmp_path / "ids.csv"
    path.write_text("id,name\n39386,ТГК-14\n\n12345,Example\n", encoding="utf-8")
    assert load_ids(path) == [39386, 12345]


def test_load_csv_russian_header(tmp_path: Path):
    path = tmp_path / "ids.csv"
    path.write_text("№,Компания\n39386,ТГК-14\n12345,Example\n", encoding="utf-8-sig")
    assert load_ids(path) == [39386, 12345]


def test_load_csv_number_column(tmp_path: Path):
    path = tmp_path / "ids.csv"
    path.write_text("number\n39386\n\nabc\n12345\n", encoding="utf-8")
    assert load_ids(path) == [39386, 12345]


def test_load_missing_file(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        load_ids(tmp_path / "missing.txt")
