"""Точечная правка xlsx: ссылки в столбец F без пересохранения книги.

openpyxl при полном сохранении теряет картинки, диаграммы и кэш сводной
таблицы, поэтому правится только XML листа: ячейки + sharedStrings +
hyperlinks внутри zip.

Раньше этот код существовал в двух копиях — в `scripts/build_outputs.py` и
`scripts/update_table.py` — и уже разошёлся: в одной был guard на отсутствующую
связь листа, в другой `AttributeError` вместо него. Теперь копия одна.

Поиск листа и его связи не зависит от порядка атрибутов в XML: Excel пишет
`name` перед `r:id`, а книги, пересохранённые в ONLYOFFICE или выгруженные из
Google Sheets, могут писать иначе.
"""
from __future__ import annotations

import os
import re
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _sheet_part(zf: zipfile.ZipFile, sheet_name: str) -> tuple[str, str]:
    """Вернуть (путь к xml листа, путь к его rels)."""
    wb = zf.read("xl/workbook.xml").decode("utf-8")
    rels = zf.read("xl/_rels/workbook.xml.rels").decode("utf-8")

    rid = None
    for tag in re.findall(r"<sheet\b[^>]*>", wb):
        if re.search(rf'\bname="{re.escape(sheet_name)}"', tag):
            found = re.search(r'\br:id="([^"]+)"', tag)
            rid = found.group(1) if found else None
            break
    if not rid:
        raise RuntimeError(f"лист «{sheet_name}» не найден в xl/workbook.xml")

    target = None
    for tag in re.findall(r"<Relationship\b[^>]*>", rels):
        if re.search(rf'\bId="{re.escape(rid)}"', tag):
            found = re.search(r'\bTarget="([^"]+)"', tag)
            target = found.group(1) if found else None
            break
    if not target:
        raise RuntimeError(
            f"лист «{sheet_name}»: связь {rid} не найдена в "
            f"xl/_rels/workbook.xml.rels")

    target = target.lstrip("/")
    part = target if target.startswith("xl/") else f"xl/{target}"
    return part, part.replace("worksheets/", "worksheets/_rels/") + ".rels"


def _col_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n


def _cell_style(sheet_xml: str, ref: str, fallback: str = "47") -> str:
    m = re.search(rf'<c r="{ref}"[^>]*\ss="(\d+)"', sheet_xml)
    return m.group(1) if m else fallback


def _set_cell(sheet_xml: str, ref: str, text: str, style: str,
              sst_index: int | None) -> str:
    """Записать строку в ячейку, сохранив стиль.

    Если есть таблица общих строк (sharedStrings) — пишем ссылку на неё
    (t="s"), это канонический формат, который понимают все редакторы.
    Иначе — inlineStr.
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
                          lambda m: f'{attr}="{int(m.group(1)) + len(texts)}"',
                          head, count=1)
        return head

    new_xml = re.sub(r"<sst[^>]*>", bump, new_xml, count=1)
    return new_xml, list(range(base, base + len(texts)))


def _ensure_r_ns(sheet_xml: str) -> str:
    """Объявить xmlns:r на корне листа, если его там нет.

    Атрибут `r:id` в `<hyperlink>` требует объявленного префикса. Excel пишет
    `xmlns:r` всегда, а книга, собранная openpyxl или пересохранённая другим
    инструментом, может его не иметь — тогда добавленная ссылка делает XML
    невалидным («unbound prefix») и файл не открывается.
    """
    m = re.match(r"<worksheet\b[^>]*>", sheet_xml)
    if not m or "xmlns:r=" in m.group(0):
        return sheet_xml
    tag = m.group(0)
    if tag.endswith("/>"):
        new_tag = tag[:-2] + f' xmlns:r="{REL_NS}"/>'
    else:
        new_tag = tag[:-1] + f' xmlns:r="{REL_NS}">'
    return sheet_xml[: m.start()] + new_tag + sheet_xml[m.end():]


def patch_links(src: Path, dst: Path, sheet: str,
                targets: list[tuple[int, str, str]]) -> Path:
    """Проставить ссылки в столбец F, не пересохраняя книгу целиком.

    targets: [(строка, текст, url)]. Читает `src`, пишет `dst`; если `dst`
    занят просмотрщиком — кладёт результат рядом в `*.tmp.xlsx` и возвращает
    этот путь.
    """
    tmp_out = dst.with_suffix(".tmp.xlsx")
    with zipfile.ZipFile(src) as zin:
        part, rels_part = _sheet_part(zin, sheet)
        sheet_xml = zin.read(part).decode("utf-8")
        rels = zin.read(rels_part).decode("utf-8") if rels_part in zin.namelist() else (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            "</Relationships>")

        # существующие гиперссылки: ref -> r:id (порядок атрибутов произвольный)
        existing: dict[str, str] = {}
        for tag in re.findall(r"<hyperlink [^>]*/>", sheet_xml):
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
        sst_new, sst_idx = (_append_shared_strings(sst, [f" {text}" for _, text, _ in targets])
                            if sst else ("", []))

        for i, (row, text, url) in enumerate(targets):
            ref = f"F{row}"
            style = _cell_style(sheet_xml, ref)
            sheet_xml = _set_cell(sheet_xml, ref, f" {text}", style,
                                  sst_idx[i] if sst_idx else None)

            if ref in existing:
                rid = existing[ref]
                rels = re.sub(rf'<Relationship Id="{rid}"[^>]*/>',
                              f'<Relationship Id="{rid}" Type="{REL_NS}/hyperlink" '
                              f'Target="{escape(url)}" TargetMode="External"/>',
                              rels, count=1)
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
            if "<hyperlinks>" in sheet_xml:
                sheet_xml = sheet_xml.replace("</hyperlinks>", block + "</hyperlinks>", 1)
            else:
                # блок <hyperlinks> ставится после dataValidations/conditionalFormatting
                anchor = re.search(r"</dataValidations>|</conditionalFormatting>|<printOptions",
                                   sheet_xml)
                pos = anchor.start() if anchor else sheet_xml.find("</worksheet>")
                sheet_xml = (sheet_xml[:pos] + f"<hyperlinks>{block}</hyperlinks>"
                             + sheet_xml[pos:])
            sheet_xml = _ensure_r_ns(sheet_xml)

        with zipfile.ZipFile(tmp_out, "w", zipfile.ZIP_DEFLATED) as zout:
            written = set()
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == part:
                    data = sheet_xml.encode("utf-8")
                elif item.filename == rels_part:
                    data = rels.encode("utf-8")
                elif item.filename == sst_part and sst_new:
                    data = sst_new.encode("utf-8")
                zout.writestr(item, data)
                written.add(item.filename)
            # у листа могло не быть своего файла связей — тогда его надо создать,
            # иначе r:id гиперссылки указывает в никуда
            if rels_part not in written:
                zout.writestr(rels_part, rels.encode("utf-8"))

    # файл может быть открыт в просмотрщике — тогда оставляем рядом копию
    try:
        os.replace(tmp_out, dst)
        return dst
    except PermissionError:
        print(f"! файл «{dst.name}» занят другой программой — сборка идёт в "
              f"«{tmp_out.name}». Закройте файл и перезапустите, чтобы получить "
              f"итоговое имя.")
        return tmp_out
