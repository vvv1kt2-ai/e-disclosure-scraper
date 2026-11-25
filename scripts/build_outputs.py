"""Итоговые файлы: заполненные ссылки в рабочей таблице + отдельный лист рейтингов.

Ссылки вставляются точечно в XML листа «Основной лист» — файл не пересохраняется
целиком, поэтому диаграммы, картинки и сводные таблицы остаются на месте
(openpyxl при полном пересохранении их теряет).

Результат:
  * «ВДО отчетность Рабочая таблица (заполнено).xlsx» — копия с заполненным F;
  * «Рейтинги ЦБ.xlsx» — рейтинги всех агентств и дата ближайшего пересмотра;
  * urls.csv — список компаний из таблицы (замена прежнего файла);
  * data/link_review.csv — что осталось сверить.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.xlsx_patch import patch_links  # noqa: E402

WB = Path("ВДО отчетность Рабочая таблица.xlsx")
WB_OUT = Path("ВДО отчетность Рабочая таблица (заполнено).xlsx")
RATINGS_OUT = Path("Рейтинги ЦБ.xlsx")
FACTS = Path("data/edisclosure_facts.json")
RATINGS = Path("data/ratings.json")
URLS_OUT = Path("urls.csv")
REVIEW_OUT = Path("data/link_review.csv")

SHEET_NAME = "Основной лист"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

# Ручные решения по спорным строкам: строка -> (id, наименование, комментарий)
OVERRIDES: dict[int, tuple[int, str, str]] = {
    129: (34262, 'АО "ПГК"', "два юрлица «ПГК»; взят действующий (активность 29.10.2026), "
                             "ИНН 7725806898 — сверить с учётным"),
    133: (13378, 'АО "СТМ"', "АО «СТМ» (Екатеринбург), активная карточка"),
    134: (38241, "ООО «ВИС ФИНАНС»", "ИНН совпадает с таблицей"),
    135: (35670, 'АО "АВТОБАН-Финанс"', "в таблице стояла ссылка на сайт Автобана; "
                                        "взят эмитент выпусков — сверить"),
    138: (38993, 'ООО КОМПАНИЯ "СИМПЛ"', "группа Simple: несколько юрлиц, выбран действующий — сверить"),
    140: (14943, 'НАО ПКО "ПКБ"', "ПКБ = Первое коллекторское бюро"),
    142: (38419, 'ООО "реСтор"', "активная карточка, ИНН с карточки"),
}
NOT_FOUND_NOTE = {
    137: "«Гидромаш» Н.Новгород на e-disclosure не найден; карточки-тёзки не подходят",
}
# Строка-маркер раздела: «ФАКУЛЬТАТИВ» — не эмитент, ссылки быть не должно.
MARKER_ROWS = {128}
# С этой строки и ниже эмитенты необязательные (пока)
OPTIONAL_FROM = 128


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


# Правка XML листа — в src/xlsx_patch.py (одна копия на оба скрипта)

def save_workbook_safe(wb, path: Path) -> Path:
    """Сохранить книгу; если файл занят просмотрщиком — сохранить рядом и сказать."""
    tmp = path.with_suffix(".tmp.xlsx")
    wb.save(tmp)
    try:
        os.replace(tmp, path)
        return path
    except PermissionError:
        print(f"! файл «{path.name}» занят другой программой — сохранено как «{tmp.name}». "
              f"Закройте файл и перезапустите сборку.")
        return tmp


# ---------------------------------------------------------------- рейтинги
def build_ratings_book(ratings: dict, ws_src) -> None:
    wb = openpyxl.Workbook()
    sh = wb.active
    sh.title = "Рейтинги ЦБ"
    headers = ["№", "Эмитент", "ИНН", "Ответственный", "Отрасль", "Вид отчётности",
               "Ссылка на E-disclosure", "Рейтинги (все агентства, реестр ЦБ)", "Уровень",
               "Ближайший пересмотр", "Дней до пересмотра",
               "Рейтинг в таблице (было)", "Комментарий"]
    sh.append(headers)
    fill = PatternFill("solid", fgColor="DDEBF7")
    for c in range(1, len(headers) + 1):
        sh.cell(1, c).font = Font(bold=True)
        sh.cell(1, c).fill = fill
        sh.cell(1, c).alignment = Alignment(wrap_text=True, vertical="center")

    for row_key, r in sorted(ratings.items(), key=lambda kv: int(kv[0])):
        row = int(row_key)
        link = ws_src.cell(row, 6).hyperlink.target if ws_src.cell(row, 6).hyperlink else ""
        note = ""
        if r.get("status") == "no_inn":
            note = "нет ИНН — рейтинг не проверен"
        elif r.get("status") == "empty":
            note = "в реестре ЦБ нет действующего рейтинга (не присваивался или отозван)"
        nearest = r.get("nearest_review") or ""
        days = r.get("days_left")
        number = ws_src.cell(row, 1).value
        sh.append([
            number if number not in (None, "") else row - 1,
            r.get("name", ""), r.get("inn", ""),
            ws_src.cell(row, 2).value or "",
            ws_src.cell(row, 7).value or "",
            ws_src.cell(row, 10).value or "",
            link,
            r.get("summary", ""), r.get("level", ""),
            dt.date.fromisoformat(nearest) if nearest else "",
            days if days is not None else "",
            r.get("old_rating", ""), note,
        ])
        if nearest:
            sh.cell(sh.max_row, 10).number_format = "DD.MM.YYYY"
        if days is not None and days < 90:
            sh.cell(sh.max_row, 11).fill = PatternFill("solid", fgColor="FFF2CC")

    for i, w in enumerate([5, 30, 14, 18, 26, 18, 46, 66, 10, 16, 12, 26, 46], 1):
        sh.column_dimensions[get_column_letter(i)].width = w
    sh.freeze_panes = "A2"
    sh.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{sh.max_row}"
    save_workbook_safe(wb, RATINGS_OUT)


def main() -> None:
    facts = load(FACTS)
    ratings = load(RATINGS)

    src = openpyxl.load_workbook(WB)
    ws = src[SHEET_NAME]

    targets: list[tuple[int, str, str]] = []
    unresolved: list[tuple[int, str, str]] = []
    for row_key, t in facts.items():
        row = int(row_key)
        if ws.cell(row, 3).value is None:
            continue
        if row in MARKER_ROWS:          # «ФАКУЛЬТАТИВ» — маркер раздела, не эмитент
            continue
        cell = ws.cell(row, 6)
        if cell.hyperlink and "e-disclosure.ru" in (cell.hyperlink.target or ""):
            continue

        if row in OVERRIDES:
            cid, name, _ = OVERRIDES[row]
            targets.append((row, name,
                            f"https://www.e-disclosure.ru/portal/files.aspx?id={cid}&type=3"))
        elif t.get("status") in ("ok", "needs_review") and t.get("link"):
            targets.append((row, t.get("card_name") or t["name"], t["link"]))
        elif t.get("status") == "not_found":
            unresolved.append((row, t["name"], NOT_FOUND_NOTE.get(row, "не найдено")))

    built = patch_links(WB, WB_OUT, SHEET_NAME, targets)

    # дальше работаем с уже пропатченным файлом — в нём есть все ссылки
    out_wb = openpyxl.load_workbook(built)
    out_ws = out_wb[SHEET_NAME]
    build_ratings_book(ratings, out_ws)

    # ---------- urls.csv ----------
    # в таблице часть строк ведёт на type=4 (МСФО) или на карточку company.aspx —
    # для скачивания отчётности нужен всегда type=3
    rows = []
    for r in range(2, out_ws.max_row + 1):
        name = out_ws.cell(r, 3).value
        if not name:
            continue
        link = out_ws.cell(r, 6).hyperlink.target if out_ws.cell(r, 6).hyperlink else None
        if not link or "e-disclosure.ru" not in link:
            continue
        m = re.search(r"[?&]id=(\d+)", link)
        if not m:
            continue
        rows.append((str(name).strip(),
                     f"https://www.e-disclosure.ru/portal/files.aspx?id={m.group(1)}&type=3"))
    with URLS_OUT.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["url", "name"])
        for name, link in rows:
            w.writerow([link, name])

    # ---------- отчёт по ссылкам ----------
    with REVIEW_OUT.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["строка", "эмитент", "статус", "тип строки", "комментарий"])
        for row_key, t in sorted(facts.items(), key=lambda kv: int(kv[0])):
            row = int(row_key)
            kind = "необязательная" if row >= OPTIONAL_FROM else "основная"
            if row in MARKER_ROWS:
                w.writerow([row, t.get("name", ""), "маркер раздела", kind,
                            "«ФАКУЛЬТАТИВ» — пометка, не эмитент; ссылка не нужна"])
            elif row in OVERRIDES:
                w.writerow([row, t.get("name", ""), "заполнено (сверить)", kind,
                            OVERRIDES[row][2]])
            elif t.get("status") == "not_found":
                w.writerow([row, t.get("name", ""), "не найдено", kind,
                            NOT_FOUND_NOTE.get(row, "")])

    print(f"ссылок проставлено: {len(targets)}")
    print(f"не разрешено: {len(unresolved)}")
    for row, name, note in unresolved:
        print(f"   r{row} {name}: {note}")
    print(f"сохранено: {built}")
    print(f"сохранено: {RATINGS_OUT}")
    print(f"сохранено: {URLS_OUT} ({len(rows)} строк)")
    print(f"сохранено: {REVIEW_OUT}")


if __name__ == "__main__":
    main()
