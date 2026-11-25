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
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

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


# ---------------------------------------------------------------- XML-правка
def _sheet_part(zf: zipfile.ZipFile, sheet_name: str) -> tuple[str, str]:
    """Вернуть (путь к xml листа, путь к его rels)."""
    wb = zf.read("xl/workbook.xml").decode("utf-8")
    rels = zf.read("xl/_rels/workbook.xml.rels").decode("utf-8")
    m = re.search(rf'<sheet [^>]*name="{re.escape(sheet_name)}"[^>]*r:id="([^"]+)"', wb)
    if not m:
        raise RuntimeError(f"лист {sheet_name} не найден")
    rid = m.group(1)
    m2 = re.search(rf'<Relationship [^>]*Id="{rid}"[^>]*Target="([^"]+)"', rels)
    if not m2:
        raise RuntimeError("не найдена связь листа")
    target = m2.group(1).lstrip("/")
    part = target if target.startswith("xl/") else f"xl/{target}"
    rels_part = part.replace("worksheets/", "worksheets/_rels/") + ".rels"
    return part, rels_part


def _cell_style(sheet_xml: str, ref: str, fallback: str = "47") -> str:
    m = re.search(rf'<c r="{ref}"[^>]*\ss="(\d+)"', sheet_xml)
    return m.group(1) if m else fallback


def _set_cell(sheet_xml: str, ref: str, text: str, style: str, sst_index: int | None) -> str:
    """Записать строку в ячейку, сохранив стиль.

    Если есть таблица общих строк (sharedStrings) — пишем ссылку на неё (t="s"),
    это канонический формат, который понимают все редакторы. Иначе — inlineStr.
    """
    if sst_index is None:
        payload = (f'<c r="{ref}" s="{style}" t="inlineStr">'
                   f'<is><t xml:space="preserve">{escape(text)}</t></is></c>')
    else:
        payload = f'<c r="{ref}" s="{style}" t="s"><v>{sst_index}</v></c>'

    pattern = rf'<c r="{ref}"[^>]*?(?:/>|>.*?</c>)'
    if re.search(pattern, sheet_xml, re.S):
        return re.sub(pattern, payload, sheet_xml, count=1, flags=re.S)

    # ячейки нет — вставляем в строку по порядку колонок
    row_num = int(re.sub(r"\D", "", ref))
    col_idx = _col_index(re.sub(r"\d", "", ref))
    m = re.search(rf'<row r="{row_num}"[^>]*>(.*?)</row>', sheet_xml, re.S)
    if not m:
        return sheet_xml
    body = m.group(1)
    insert_at = len(body)
    for cm in re.finditer(r'<c r="([A-Z]+)\d+"', body):
        if _col_index(cm.group(1)) > col_idx:
            insert_at = cm.start()
            break
    new_body = body[:insert_at] + payload + body[insert_at:]
    return sheet_xml[: m.start(1)] + new_body + sheet_xml[m.end(1):]


def _append_shared_strings(sst_xml: str, texts: list[str]) -> tuple[str, list[int]]:
    """Дописать строки в sharedStrings.xml, вернуть новые индексы."""
    base = len(re.findall(r"<si>|<si ", sst_xml))
    items = "".join(
        f'<si><t xml:space="preserve">{escape(t)}</t></si>' for t in texts)
    new_xml = sst_xml.replace("</sst>", items + "</sst>")

    def bump(match: re.Match) -> str:
        head = match.group(0)
        for attr in ("count", "uniqueCount"):
            head = re.sub(rf'{attr}="(\d+)"',
                          lambda m: f'{attr}="{int(m.group(1)) + len(texts)}"', head, count=1)
        return head

    new_xml = re.sub(r"<sst[^>]*>", bump, new_xml, count=1)
    return new_xml, list(range(base, base + len(texts)))


def _col_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n


def patch_links(targets: list[tuple[int, str, str]]) -> Path:
    """targets: [(строка, текст, url)] — проставить ссылки в столбец F."""
    tmp_out = WB_OUT.with_suffix(".tmp.xlsx")
    with zipfile.ZipFile(WB) as zin:
        part, rels_part = _sheet_part(zin, SHEET_NAME)
        sheet = zin.read(part).decode("utf-8")
        rels = zin.read(rels_part).decode("utf-8") if rels_part in zin.namelist() else (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '</Relationships>')

        # существующие гиперссылки: ref -> r:id (порядок атрибутов произвольный)
        existing: dict[str, str] = {}
        for tag in re.findall(r"<hyperlink [^>]*/>", sheet):
            rid_m = re.search(r'r:id="([^"]+)"', tag)
            ref_m = re.search(r'ref="([^"]+)"', tag)
            if rid_m and ref_m:
                existing[ref_m.group(1)] = rid_m.group(1)

        used_ids = set(re.findall(r'Id="([^"]+)"', rels))
        new_links: list[str] = []
        new_rels: list[str] = []

        # общие строки: пишем ссылки на sharedStrings (а не inlineStr)
        sst_part = "xl/sharedStrings.xml"
        sst = zin.read(sst_part).decode("utf-8") if sst_part in zin.namelist() else ""
        sst_new, sst_idx = _append_shared_strings(sst, [f" {text}" for _, text, _ in targets]) \
            if sst else ("", [])

        for i, (row, text, url) in enumerate(targets):
            ref = f"F{row}"
            style = _cell_style(sheet, ref)
            sheet = _set_cell(sheet, ref, f" {text}", style,
                              sst_idx[i] if sst_idx else None)

            if ref in existing:
                rid = existing[ref]
                rels = re.sub(rf'<Relationship Id="{rid}"[^>]*/>',
                              f'<Relationship Id="{rid}" Type="{REL_NS}/hyperlink" '
                              f'Target="{escape(url)}" TargetMode="External"/>', rels, count=1)
            else:
                n = 1
                while f"rIdLink{row}_{n}" in used_ids:
                    n += 1
                rid = f"rIdLink{row}_{n}"
                used_ids.add(rid)
                new_rels.append(f'<Relationship Id="{rid}" Type="{REL_NS}/hyperlink" '
                                f'Target="{escape(url)}" TargetMode="External"/>')
                new_links.append(f'<hyperlink r:id="{rid}" ref="{ref}"/>')

        if new_rels:
            rels = rels.replace("</Relationships>", "".join(new_rels) + "</Relationships>")

        if new_links:
            block = "".join(new_links)
            if "<hyperlinks>" in sheet:
                sheet = sheet.replace("</hyperlinks>", block + "</hyperlinks>", 1)
            else:
                # блок <hyperlinks> ставится после dataValidations/conditionalFormatting
                anchor = re.search(r"</dataValidations>|</conditionalFormatting>|<printOptions", sheet)
                pos = anchor.start() if anchor else sheet.find("</worksheet>")
                sheet = sheet[:pos] + f"<hyperlinks>{block}</hyperlinks>" + sheet[pos:]

        with zipfile.ZipFile(tmp_out, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == part:
                    data = sheet.encode("utf-8")
                elif item.filename == rels_part:
                    data = rels.encode("utf-8")
                elif item.filename == sst_part and sst_new:
                    data = sst_new.encode("utf-8")
                zout.writestr(item, data)

    # файл может быть открыт в просмотрщике — тогда оставляем рядом копию
    try:
        os.replace(tmp_out, WB_OUT)
        return WB_OUT
    except PermissionError:
        print(f"! файл «{WB_OUT.name}» занят другой программой — "
              f"сборка идёт в «{tmp_out.name}». Закройте файл и перезапустите, "
              f"чтобы получить итоговое имя.")
        return tmp_out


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

    built = patch_links(targets)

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
