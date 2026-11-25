"""Дефектные архивы: запись в data/needs_review.csv.

Статус `needs_review` раньше умирал вместе с процессом — оставался только в
`logs/unpack.log`, а `scripts/sync_missing.py` ждал файл. Тесты фиксируют, что
запись появляется, не дублируется и совпадает по формату с ожиданиями
`sync_missing.py` (разделитель `;`, utf-8-sig, период вида «6мес 2026»).
"""
from __future__ import annotations

import csv
import zipfile
from pathlib import Path

import pytest

import unpack
from scripts.sync_missing import parse_period


def read_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f, delimiter=";"))


def make_zip(path: Path, members: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path


def test_first_write_creates_file_with_header(tmp_path: Path) -> None:
    target = tmp_path / "needs_review.csv"
    unpack._append_needs_review(Path("Спектр_9мес_2025.zip"),
                                {"company": "Спектр", "period": "9мес", "year": "2025"},
                                "только пояснения", target)

    rows = read_rows(target)
    assert len(rows) == 1
    assert rows[0] == {"архив": "Спектр_9мес_2025.zip", "эмитент": "Спектр",
                       "период": "9мес 2025", "причина": "только пояснения"}
    assert target.read_bytes().startswith(b"\xef\xbb\xbf"), "BOM должен быть один, в начале"


def test_same_archive_with_same_reason_is_not_duplicated(tmp_path: Path) -> None:
    target = tmp_path / "needs_review.csv"
    meta = {"company": "Спектр", "period": "9мес", "year": "2025"}
    unpack._append_needs_review(Path("Спектр_9мес_2025.zip"), meta, "причина 1", target)
    before = target.read_text(encoding="utf-8-sig")
    unpack._append_needs_review(Path("Спектр_9мес_2025.zip"), meta, "причина 1", target)

    assert target.read_text(encoding="utf-8-sig") == before
    assert len(read_rows(target)) == 1


def test_changed_reason_updates_the_row(tmp_path: Path) -> None:
    """Правила уточнили — вердикт по тому же архиву меняется, строки не плодятся."""
    target = tmp_path / "needs_review.csv"
    meta = {"company": "Спектр", "period": "9мес", "year": "2025"}
    unpack._append_needs_review(Path("Спектр_9мес_2025.zip"), meta, "старый вердикт", target)
    unpack._append_needs_review(Path("Спектр_9мес_2025.zip"), meta, "новый вердикт", target)

    rows = read_rows(target)
    assert len(rows) == 1
    assert rows[0]["причина"] == "новый вердикт"


def test_second_archive_is_appended(tmp_path: Path) -> None:
    target = tmp_path / "needs_review.csv"
    unpack._append_needs_review(Path("A_6мес_2026.zip"),
                                {"company": "A", "period": "6мес", "year": "2026"},
                                "только пояснения", target)
    unpack._append_needs_review(Path("B_6мес_2026.zip"),
                                {"company": "B", "period": "6мес", "year": "2026"},
                                "только XLSX", target)

    rows = read_rows(target)
    assert [r["архив"] for r in rows] == ["A_6мес_2026.zip", "B_6мес_2026.zip"]
    assert target.read_bytes().count(b"\xef\xbb\xbf") == 1, "BOM не должен повторяться"


def test_period_is_parsable_by_sync_missing(tmp_path: Path) -> None:
    target = tmp_path / "needs_review.csv"
    unpack._append_needs_review(Path("X_9мес_2025.zip"),
                                {"company": "X", "period": "9мес", "year": "2025"},
                                "причина", target)

    assert parse_period(read_rows(target)[0]["период"]) == ("9", "2025")


def test_office_only_archive_is_recorded(tmp_path: Path, monkeypatch) -> None:
    """Архив только с XLSX: статус needs_review и строка в файле."""
    target = tmp_path / "needs_review.csv"
    monkeypatch.setattr(unpack, "NEEDS_REVIEW", target)

    downloads = tmp_path / "downloads"
    downloads.mkdir()
    archive = make_zip(downloads / "Органик парк_6мес_2026.zip",
                       {"Форма 1.xlsx": b"PK\x03\x04fake"})

    result = unpack.unpack_archive(archive, downloads, delete_archive=False,
                                   log_file=tmp_path / "unpack.log")

    assert result["status"] == "needs_review"
    rows = read_rows(target)
    assert rows[0]["эмитент"] == "Органик парк"
    assert rows[0]["период"] == "6мес 2026"
    assert "XLSX" in rows[0]["причина"]


def test_notes_only_archive_is_recorded(tmp_path: Path, monkeypatch) -> None:
    """В архиве только пояснения: форм нет, PDF не создан, строка записана."""
    target = tmp_path / "needs_review.csv"
    monkeypatch.setattr(unpack, "NEEDS_REVIEW", target)

    downloads = tmp_path / "downloads"
    downloads.mkdir()
    archive = make_zip(
        downloads / "Спектр_9мес_2025.zip",
        {"Пояснения к бухгалтерской отчётности.pdf": b"%PDF-1.4 notes"})

    result = unpack.unpack_archive(archive, downloads, delete_archive=False,
                                   log_file=tmp_path / "unpack.log")

    assert result["status"] == "needs_review"
    assert "пояснения" in result["error"]
    rows = read_rows(target)
    assert rows[0]["архив"] == "Спектр_9мес_2025.zip"
    assert rows[0]["период"] == "9мес 2025"


def test_fallback_is_recorded_but_file_kept(tmp_path: Path, monkeypatch) -> None:
    """Роль файла не опознана: файл создаётся, но случай попадает на сверку."""
    target = tmp_path / "needs_review.csv"
    monkeypatch.setattr(unpack, "NEEDS_REVIEW", target)

    downloads = tmp_path / "downloads"
    downloads.mkdir()
    archive = make_zip(downloads / "НеоПак_9мес_2025.zip",
                       {"Скан_0001.pdf": b"%PDF-1.4 unknown"})

    result = unpack.unpack_archive(archive, downloads, delete_archive=False,
                                   log_file=tmp_path / "unpack.log")

    assert result["status"] == "ok"
    assert result["pick"] == "fallback"
    assert (downloads / "НеоПак_9мес_2025.pdf").exists(), "файл должен остаться"

    rows = read_rows(target)
    assert len(rows) == 1
    assert "запасному правилу" in rows[0]["причина"]
    assert "Скан_0001.pdf" in rows[0]["причина"], "в причине должно быть имя файла"
    assert rows[0]["эмитент"] == "НеоПак"


def test_confident_pick_is_not_recorded(tmp_path: Path, monkeypatch) -> None:
    """Обычная форма по имени — без записи на сверку."""
    target = tmp_path / "needs_review.csv"
    monkeypatch.setattr(unpack, "NEEDS_REVIEW", target)

    downloads = tmp_path / "downloads"
    downloads.mkdir()
    archive = make_zip(downloads / "Спектр_9мес_2025.zip",
                       {"Бухгалтерский баланс.pdf": b"%PDF-1.4 form"})

    result = unpack.unpack_archive(archive, downloads, delete_archive=False,
                                   log_file=tmp_path / "unpack.log")

    assert result["status"] == "ok"
    assert result["pick"] != "fallback"
    assert not target.exists(), "уверенный выбор не должен попадать на сверку"
