"""Проверки фильтра PDF: пояснения не должны выигрывать у отчётности."""
from pathlib import Path

import pytest

from src.pdf_pick import analyse, classify, fix_mojibake, plan


@pytest.mark.parametrize("name,role", [
    ("2025.09 - Баланс - Энерготехсервис.pdf", "balance"),
    ("2025.09 - ОФР - Энерготехсервис.pdf", "pnl"),
    ("2025.09 - ОДДС - Энерготехсервис.pdf", "cashflow"),
    ("2025.09 - Отчет об изменении капитала - Энерготехсервис.pdf", "equity"),
    ("Кокс Бухгалтерский баланс на 30.09.2026 г..pdf", "balance"),
    ("Кокс Отчет о финансовых результатах за 9 месяцев 2026 г..pdf", "pnl"),
    ("Бухгалтерская отчетность 9 месяцев 2026г.pdf", "full"),
    ("Бух отч 9мес2026 АФ.pdf", "full"),
    ("БО 6 мес 2025_ЛКХ.pdf", "full"),
    # отрицательные роли
    ("2025.09 - Пояснения - Энерготехсервис.pdf", "notes"),
    ("ПЗ 9мес 2026 АФ.pdf", "notes"),
    ("Пояснительная записка к бухгалтерской отчетности 9 Месяцев 2026.pdf", "notes"),
    ("справка_аморт_ИС.pdf", "reference"),
    ("Аудиторское заключение 2025.pdf", "audit"),
])
def test_classify_roles(name: str, role: str) -> None:
    assert classify(Path(name)).role == role


def test_notes_are_negative() -> None:
    assert classify(Path("2025.09 - Пояснения - Энерготехсервис.pdf")).negative


@pytest.mark.parametrize("name,role", [
    # отчётность с пояснениями в одном файле — это полный комплект, не пояснения
    ("АО СПМК Бухгалтерская отчетность 9 мес 2026 г с пояснениями и приложениями.pdf", "full"),
    ("ФЭС-Агро Бух отчетность 9мес2026 с Пояснениями и приложениями.pdf", "full"),
    # другие обозначения того же полного комплекта
    ("Отчетность_Пояснения_9мес2026г..pdf", "full"),
    ("БФО 9 месяцев 2025 + пояснения_ИКЦ.pdf", "full"),
    ("БФО 9 мес. 25 + пояснительная.pdf", "full"),
    ("фсбу 4 с расшифровками 3кв2025 + пояснения.pdf", "full"),
    # а здесь пояснения стоят первыми — файл действительно про пояснения
    ("Пояснения к бухгалтерскому балансу за 2025.pdf", "notes"),
    ("Пояснения к бухгалтерской отчетности 9 Месяцев 2026_compressed.pdf", "notes"),
    ("Пояснение к БО за 9 мес.2025г. ЛК СПЕКТР.pdf", "notes"),
    # «ПИ» — пояснительная информация, «перечень инсайдерской информации» —
    # раскрытие, но не отчётность: такие файлы не должны становиться отчётом
    ("ПИ ООО ЛК Спектр 30.09.2026_v6.pdf", "notes"),
    ("Перечень инсайдерской информации 30.09.2025.pdf", "reference"),
])
def test_position_decides_between_full_and_notes(name: str, role: str) -> None:
    """Роль определяется самым ранним признаком в имени, а не порядком правил."""
    assert classify(Path(name)).role == role


def test_single_file_with_notes_is_taken(tmp_path: Path) -> None:
    files = _touch(tmp_path,
                   ["АО СПМК Бухгалтерская отчетность 9 мес 2026 г с пояснениями и приложениями.pdf"],
                   [4_000_000])
    picked, how = plan(analyse(files))
    assert how == "full"
    assert len(picked) == 1


def test_mojibake_is_recovered() -> None:
    broken = "è«¬ß üπσúá½ΓÑαß¬¿⌐ íá½á¡ß ¡á 30.09.2025 ú."
    assert "Кокс" in fix_mojibake(broken)


def _touch(tmp_path: Path, names: list[str], sizes: list[int]) -> list[Path]:
    out = []
    for name, size in zip(names, sizes):
        p = tmp_path / name
        p.write_bytes(b"x" * size)
        out.append(p)
    return out


def test_forms_win_over_bigger_notes(tmp_path: Path) -> None:
    """Пояснения крупнее — всё равно отбрасываются, формы склеиваются."""
    files = _touch(tmp_path, [
        "Кокс Бухгалтерский баланс на 30.09.2026 г..pdf",
        "Кокс Отчет о финансовых результатах за 9 месяцев 2026 г..pdf",
        "Кокс Пояснения к ББ и ОФР за 9 месяцев 2026 г..pdf",
    ], [649_000, 243_000, 5_924_000])

    picked, how = plan(analyse(files))
    assert how == "forms"
    assert [p.role for p in picked] == ["balance", "pnl"]
    assert all("Пояснения" not in p.path.name for p in picked)


def test_full_report_preferred(tmp_path: Path) -> None:
    files = _touch(tmp_path, ["Бух отч 9мес2026 АФ.pdf", "ПЗ 9мес 2026 АФ.pdf"],
                   [3_772_597, 615_000])
    picked, how = plan(analyse(files))
    assert how == "full"
    assert picked[0].path.name.startswith("Бух отч")


def test_only_notes_gives_empty(tmp_path: Path) -> None:
    files = _touch(tmp_path, ["Пояснительная записка.pdf"], [1_000_000])
    picked, how = plan(analyse(files))
    assert picked == []
    assert how == "only_notes"