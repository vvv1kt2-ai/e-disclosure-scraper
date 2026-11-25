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
from src.sheet_schema import COL_INDUSTRY, COL_LINK, COL_NAME, COL_NO, COL_REPORT_TYPE, COL_RESPONSIBLE  # noqa: E402

WB = Path("ВДО отчетность Рабочая таблица.xlsx")
WB_OUT = Path("ВДО отчетность Рабочая таблица (заполнено).xlsx")
RATINGS_OUT = Path("Рейтинги ЦБ.xlsx")
FACTS = Path("data/edisclosure_facts.json")
RATINGS = Path("data/ratings.json")
URLS_OUT = Path("urls.csv")
REVIEW_OUT = Path("data/link_review.csv")

SHEET_NAME = "Основной лист"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

# Ручные решения по спорным строкам: имя эмитента -> (id, наименование, комментарий).
# Ключ — имя, а не номер строки: строки в таблице вставляют и удаляют, и номера
# разъезжаются (так и вышло: все записи фактов оказались сдвинуты на 2–3 строки).
OVERRIDES: dict[str, tuple[int, str, str]] = {
    "ПГК": (34262, 'АО "ПГК"', "два юрлица «ПГК»; взят действующий (активность 29.10.2026), "
                               "ИНН 7725806898 — сверить с учётным"),
    "СТМ": (13378, 'АО "СТМ"', "АО «СТМ» (Екатеринбург), активная карточка"),
    "ВИС ФИНАНС": (38241, "ООО «ВИС ФИНАНС»", "ИНН совпадает с таблицей"),
    "Автобан": (35670, 'АО "АВТОБАН-Финанс"', "в таблице стояла ссылка на сайт Автобана; "
                                              "взят эмитент выпусков — сверить"),
    "Симпл": (38993, 'ООО КОМПАНИЯ "СИМПЛ"', "группа Simple: несколько юрлиц, выбран "
                                             "действующий — сверить"),
    "ПКБ": (14943, 'НАО ПКО "ПКБ"', "ПКБ = Первое коллекторское бюро"),
    "Рестор": (38419, 'ООО "реСтор"', "активная карточка, ИНН с карточки"),
}
NOT_FOUND_NOTE = {
    "Гидромаш": "«Гидромаш» Н.Новгород на e-disclosure не найден; карточки-тёзки не подходят",
}
# «ФАКУЛЬТАТИВ» — маркер раздела, а не эмитент: ссылки быть не должно.
MARKER_NAMES = {"факультатив"}


def _name_key(name: str) -> str:
    """Ключ сопоставления: без кавычек, правовых форм, пунктуации и регистра."""
    s = str(name or "").replace("«", '"').replace("»", '"')
    s = re.sub(r"\b(ОАО|ПАО|ЗАО|АО|ООО|НАО|ПКО|ГК)\b", " ", s, flags=re.I)
    s = re.sub(r'["\u201c\u201d]', " ", s)
    s = re.sub(r"[^\w\s-]", " ", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def build_index(names) -> dict[str, list[int]]:
    """{нормализованное имя: [номера строк]} по текущей книге."""
    index: dict[str, list[int]] = {}
    for row, name in names:
        if name:
            index.setdefault(_name_key(str(name)), []).append(row)
    return index


def resolve_row(name: str, index: dict[str, list[int]]) -> int | None:
    """Строка по имени: точное совпадение, иначе единственное вхождение."""
    key = _name_key(name)
    if not key:
        return None
    rows = index.get(key)
    if rows:
        return rows[0] if len(rows) == 1 else None      # неоднозначно — решает человек
    hits = [r for k, rs in index.items() if key in k or k in key for r in rs]
    return hits[0] if len(hits) == 1 else None


def sheet_index(ws) -> dict[str, list[int]]:
    return build_index((r, ws.cell(r, COL_NAME).value) for r in range(2, ws.max_row + 1))


def bind_to_rows(facts: dict, ws) -> tuple[dict[int, dict], list[str]]:
    """Перепривязать факты к текущим строкам по имени эмитента.

    `data/edisclosure_facts.json` собран под прежнюю разметку: после вставки
    строк номера разъехались, и запись про одну компанию попадала в строку
    другой (Рольф — в «Л-старт»). Возвращает {строка: факт} и список имён,
    которые не разрешились однозначно.
    """
    index = sheet_index(ws)
    bound: dict[int, dict] = {}
    unresolved: list[str] = []
    for t in facts.values():
        name = str(t.get("name", ""))
        row = resolve_row(name, index)
        if row is None or row in bound:
            unresolved.append(name)
            continue
        bound[row] = t
    return bound, unresolved


def marker_row(ws) -> int | None:
    """Номер строки-маркера «ФАКУЛЬТАТИВ» в текущей книге (а не константа)."""
    for r in range(2, ws.max_row + 1):
        if _name_key(ws.cell(r, COL_NAME).value) in MARKER_NAMES:
            return r
    return None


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
        link = ws_src.cell(row, COL_LINK).hyperlink.target if ws_src.cell(row, COL_LINK).hyperlink else ""
        note = ""
        if r.get("status") == "no_inn":
            note = "нет ИНН — рейтинг не проверен"
        elif r.get("status") == "empty":
            note = "в реестре ЦБ нет действующего рейтинга (не присваивался или отозван)"
        nearest = r.get("nearest_review") or ""
        days = r.get("days_left")
        number = ws_src.cell(row, COL_NO).value
        sh.append([
            number if number not in (None, "") else row - 1,
            r.get("name", ""), r.get("inn", ""),
            ws_src.cell(row, COL_RESPONSIBLE).value or "",
            ws_src.cell(row, COL_INDUSTRY).value or "",
            ws_src.cell(row, COL_REPORT_TYPE).value or "",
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


def _pick(key: str, table: dict):
    """Значение из словаря по нормализованному ключу: точно, иначе единственное вхождение."""
    if key in table:
        return table[key]
    hits = [v for k, v in table.items() if k and (k in key or key in k)]
    return hits[0] if len(hits) == 1 else None


def main() -> None:
    facts = load(FACTS)
    ratings = load(RATINGS)

    src = openpyxl.load_workbook(WB)
    ws = src[SHEET_NAME]

    # Факты собраны под прежнюю разметку листа: номера строк в файле устарели,
    # поэтому строки определяются по имени эмитента, а не по номеру.
    bound, unresolved_names = bind_to_rows(facts, ws)
    marker = marker_row(ws)
    optional_from = marker or 0
    overrides = {_name_key(k): v for k, v in OVERRIDES.items()}
    notes = {_name_key(k): v for k, v in NOT_FOUND_NOTE.items()}

    targets: list[tuple[int, str, str]] = []
    unresolved: list[tuple[int, str, str]] = []
    for row in sorted(bound):
        t = bound[row]
        name = str(ws.cell(row, COL_NAME).value or "").strip()
        key = _name_key(name)
        if key in MARKER_NAMES:         # «ФАКУЛЬТАТИВ» — маркер раздела, не эмитент
            continue
        cell = ws.cell(row, COL_LINK)
        if cell.hyperlink and "e-disclosure.ru" in (cell.hyperlink.target or ""):
            continue

        ov = _pick(key, overrides)
        if ov:
            cid, card, _ = ov
            targets.append((row, card,
                            f"https://www.e-disclosure.ru/portal/files.aspx?id={cid}&type=3"))
        elif t.get("status") in ("ok", "needs_review") and t.get("link"):
            targets.append((row, t.get("card_name") or t["name"], t["link"]))
        elif t.get("status") == "not_found":
            unresolved.append((row, name, _pick(key, notes) or "не найдено"))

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
        name = out_ws.cell(r, COL_NAME).value
        if not name:
            continue
        link = out_ws.cell(r, COL_LINK).hyperlink.target if out_ws.cell(r, COL_LINK).hyperlink else None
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
        for row in sorted(bound):
            t = bound[row]
            name = str(ws.cell(row, COL_NAME).value or "").strip()
            key = _name_key(name)
            kind = ("необязательная" if optional_from and row >= optional_from
                    else "основная")
            if key in MARKER_NAMES:
                w.writerow([row, name, "маркер раздела", kind,
                            "«ФАКУЛЬТАТИВ» — пометка, не эмитент; ссылка не нужна"])
            elif _pick(key, overrides):
                w.writerow([row, name, "заполнено (сверить)", kind, _pick(key, overrides)[2]])
            elif t.get("status") == "not_found":
                w.writerow([row, name, "не найдено", kind, _pick(key, notes) or ""])

    print(f"ссылок проставлено: {len(targets)}")
    print(f"не разрешено: {len(unresolved) + len(unresolved_names)}")
    for row, name, note in unresolved:
        print(f"   r{row} {name}: {note}")
    for name in unresolved_names:
        print(f"   ?  {name}: нет однозначной строки в таблице по имени")
    print(f"сохранено: {built}")
    print(f"сохранено: {RATINGS_OUT}")
    print(f"сохранено: {URLS_OUT} ({len(rows)} строк)")
    print(f"сохранено: {REVIEW_OUT}")


if __name__ == "__main__":
    main()
