"""Временный каталог распаковки: изоляция прогонов и коллизии имён.

Раньше все архивы распаковывались в общий `downloads/_tmp_unpack`, а
`extract_rar` возвращал всё содержимое каталога. После убитого прогона в нём
оставались файлы, и чужой PDF мог быть принят за отчёт следующей компании.
Плюс два одноимённых PDF из разных папок архива молча затирали друг друга.
"""
from __future__ import annotations

import zipfile
from pathlib import Path

import unpack


def make_zip(path: Path, members: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path


def test_same_names_in_different_folders_both_survive(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "a.zip", {
        "форма/Баланс.pdf": b"%PDF-1.4 first",
        "копия/Баланс.pdf": b"%PDF-1.4 second",
    })
    dest = tmp_path / "out"
    dest.mkdir()

    files = unpack.extract_zip(archive, dest)

    assert len(files) == 2, "один из одноимённых файлов потерян"
    assert len({f.name for f in files}) == 2
    assert {f.read_bytes() for f in files} == {b"%PDF-1.4 first", b"%PDF-1.4 second"}


def test_temp_dir_is_per_archive_and_removed(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    archive = make_zip(downloads / "Спектр_9мес_2025.zip",
                       {"Баланс.pdf": b"%PDF-1.4 form"})

    unpack.unpack_archive(archive, downloads, delete_archive=False,
                          log_file=tmp_path / "unpack.log")

    assert not list(downloads.glob("_unpack_*")), "временный каталог не убран"
    assert (downloads / "Спектр_9мес_2025.pdf").exists()


def test_leftover_from_killed_run_does_not_leak(tmp_path: Path) -> None:
    """Остаток прошлого прогона не должен попасть в разбор нового архива."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    leftover = downloads / "_tmp_unpack"
    leftover.mkdir()
    (leftover / "Чужой отчёт.pdf").write_bytes(b"%PDF-1.4 alien")

    archive = make_zip(downloads / "Спектр_9мес_2025.zip",
                       {"Баланс.pdf": b"%PDF-1.4 form"})

    result = unpack.unpack_archive(archive, downloads, delete_archive=False,
                                   log_file=tmp_path / "unpack.log")

    assert result["status"] == "ok"
    assert result["extracted"] == ["Спектр_9мес_2025.pdf"]
    assert all("Чужой" not in name for name in result["skipped"])


def test_stale_dirs_are_cleaned_before_run(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "_tmp_unpack").mkdir()
    (downloads / "_unpack_abc").mkdir()

    removed = unpack._clean_stale_tmp(downloads)

    assert removed == 2
    assert not list(downloads.glob("_unpack_*"))
    assert not (downloads / "_tmp_unpack").exists()


def test_unique_path_numbers_collisions(tmp_path: Path) -> None:
    first = tmp_path / "Баланс.pdf"
    first.write_bytes(b"1")

    second = unpack._unique_path(tmp_path / "Баланс.pdf")
    second.write_bytes(b"2")
    third = unpack._unique_path(tmp_path / "Баланс.pdf")

    assert second.name == "Баланс_2.pdf"
    assert third.name == "Баланс_3.pdf"
    assert first.read_bytes() == b"1"
