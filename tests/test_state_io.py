"""Состояние скрапера: атомарная запись и устойчивое чтение.

`state.json` — кэш скачанного, но падение на нём блокировало все следующие
запуски. Тесты фиксируют поведение: битый файл откладывается, форма
проверяется, запись не оставляет обрезанных файлов.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import scraper


def make_scraper(state_file: Path) -> scraper.DisclosureScraper:
    """Экземпляр без запуска браузера: нужны только paths и state."""
    obj = object.__new__(scraper.DisclosureScraper)
    obj.paths = {"state_file": str(state_file)}
    obj.state = {"downloaded": {}, "last_run": None}
    return obj


def test_missing_file_gives_empty_state(tmp_path: Path) -> None:
    sc = make_scraper(tmp_path / "state.json")
    assert sc._load_state() == {"downloaded": {}, "last_run": None}


def test_save_then_load_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    sc = make_scraper(path)
    sc.state = {"downloaded": {"СПМК_6мес_2026.zip": {"filename": "СПМК_6мес_2026.pdf"}},
                "last_run": "2026-11-25 11:45:00"}
    sc._save_state()

    assert json.loads(path.read_text(encoding="utf-8"))["downloaded"]
    assert not (tmp_path / "state.json.tmp").exists(), "временный файл не убран"

    fresh = make_scraper(path)
    assert fresh._load_state()["last_run"] == "2026-11-25 11:45:00"


def test_truncated_file_is_quarantined(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text('{"downloaded": {"a": ', encoding="utf-8")

    sc = make_scraper(path)
    state = sc._load_state()

    assert state == {"downloaded": {}, "last_run": None}
    assert not path.exists(), "битый файл должен быть отложен, а не оставлен на месте"
    assert list(tmp_path.glob("state.corrupt-*.json")), "копия битого файла не найдена"


def test_null_downloaded_is_repaired(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text('{"downloaded": null, "last_run": null}', encoding="utf-8")

    state = make_scraper(path)._load_state()

    assert state["downloaded"] == {}


def test_non_object_json_gives_empty_state(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")

    assert make_scraper(path)._load_state() == {"downloaded": {}, "last_run": None}


def test_save_does_not_truncate_on_failure(tmp_path: Path) -> None:
    """Если сериализация падает, старый файл остаётся целым."""
    path = tmp_path / "state.json"
    sc = make_scraper(path)
    sc.state = {"downloaded": {"x": {"filename": "x.pdf"}}, "last_run": None}
    sc._save_state()
    before = path.read_text(encoding="utf-8")

    sc.state = {"downloaded": {"y": object()}, "last_run": None}  # не сериализуется
    with pytest.raises(TypeError):
        sc._save_state()

    assert path.read_text(encoding="utf-8") == before
