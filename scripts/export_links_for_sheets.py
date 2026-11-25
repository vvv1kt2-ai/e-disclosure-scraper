"""Выгрузка ссылок на отчётность для вставки в Google Sheets.

Ссылки отдаются настоящими гиперссылками (HTML <a href>), а не текстом:
при копировании таблицы из браузера в Google Sheets ссылки сохраняются
как рабочие. Дополнительно — TSV с формулами =HYPERLINK(...).

Правило по type:
  * type=3 — РСБУ (бухгалтерская отчётность), для всех строк с карточкой;
  * type=4 — консолидированная (МСФО), только для строк, где в столбце
    «Вид отчетности для анализа» указано МСФО.
"""
from __future__ import annotations

import csv
import html
import re
from pathlib import Path

import openpyxl
from src.sheet_schema import COL_LINK, COL_NAME, COL_REPORT_TYPE  # noqa: E402

WB = Path("ВДО отчетность Рабочая таблица (заполнено).xlsx")
SHEET = "Основной лист"
HTML_OUT = Path("для_вставки_ссылки.html")
TSV_OUT = Path("для_вставки_ссылки.tsv")
CSV_OUT = Path("data/links_export.csv")

BASE = "https://www.e-disclosure.ru/portal/files.aspx"


def display_name(cell_value: str) -> str:
    return (cell_value or "").strip()


def main() -> None:
    wb = openpyxl.load_workbook(WB)
    ws = wb[SHEET]

    # последняя строка с названием эмитента (ниже — пустое место листа)
    last_row = 1
    for r in range(2, ws.max_row + 1):
        if ws.cell(r, COL_NAME).value:
            last_row = r

    rows = []
    for r in range(2, last_row + 1):
        name = ws.cell(r, COL_NAME).value
        link = ws.cell(r, COL_LINK).hyperlink.target if ws.cell(r, COL_LINK).hyperlink else None
        cid = None
        if link and "e-disclosure.ru" in link:
            m = re.search(r"id=(\d+)", link)
            cid = m.group(1) if m else None
        report_type = str(ws.cell(r, COL_REPORT_TYPE).value or "").strip()
        # МСФО-строка: либо в столбце «Вид отчётности» стоит МСФО,
        # либо в таблице уже стоит ссылка на type=4
        is_msfo = "МСФО" in report_type.upper() or "type=4" in (link or "")
        # пустые строки таблицы тоже выводим — иначе при вставке колонки съедет порядок
        rows.append({
            "row": r,
            "name": str(name).strip() if name else "",
            "label": display_name(ws.cell(r, COL_LINK).value) or (str(name).strip() if name else ""),
            "rsbu": f"{BASE}?id={cid}&type=3" if cid else "",
            "msfo": f"{BASE}?id={cid}&type=4" if (cid and is_msfo) else "",
            "type_col": report_type,
            "optional": r >= 128,
        })

    # ---------- HTML для копирования в Google Sheets ----------
    head = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<title>Ссылки на отчётность e-disclosure</title>
<style>
 body{font:14px/1.45 -apple-system,Segoe UI,Roboto,Arial,sans-serif;margin:24px;color:#111}
 h1{font-size:18px;margin:0 0 6px}
 p.note{color:#555;margin:0 0 14px}
 table{border-collapse:collapse}
 th,td{border:1px solid #c9d3dd;padding:5px 9px;text-align:left;white-space:nowrap}
 th{background:#ddebf7;font-weight:600}
 tr.opt td{background:#fbf7ea}
 a{color:#0b57d0}
</style></head><body>
<h1>Ссылки на отчётность e-disclosure</h1>
<p class="note">Выделите таблицу целиком, скопируйте и вставьте в Google Sheets —
ссылки перенесутся как рабочие гиперссылки. Жёлтым — необязательные строки (с 128-й).</p>
<table>
<tr><th>Строка</th><th>Эмитент</th><th>РСБУ (type=3)</th><th>Консолидированная (type=4)</th><th>Вид отчётности</th></tr>
"""
    body = []
    for x in rows:
        cls = ' class="opt"' if x["optional"] else ""
        msfo = (f'<a href="{html.escape(x["msfo"])}">{html.escape(x["label"])}</a>'
                if x["msfo"] else "")
        body.append(
            f'<tr{cls}><td>{x["row"]}</td><td>{html.escape(x["name"])}</td>'
            f'<td><a href="{html.escape(x["rsbu"])}">{html.escape(x["label"])}</a></td>'
            f'<td>{msfo}</td><td>{html.escape(x["type_col"])}</td></tr>')
    HTML_OUT.write_text(head + "\n".join(body) + "\n</table></body></html>", encoding="utf-8")

    # ---------- TSV с формулами (резервный вариант) ----------
    with TSV_OUT.open("w", encoding="utf-8", newline="") as f:
        f.write("Строка\tЭмитент\tРСБУ (type=3)\tКонсолидированная (type=4)\n")
        for x in rows:
            rsbu = f'=HYPERLINK("{x["rsbu"]}";"{x["label"]}")'
            msfo = f'=HYPERLINK("{x["msfo"]}";"{x["label"]}")' if x["msfo"] else ""
            f.write(f'{x["row"]}\t{x["name"]}\t{rsbu}\t{msfo}\n')

    # ---------- CSV для машинной обработки ----------
    with CSV_OUT.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["строка", "эмитент", "rsbu_type3", "msfo_type4", "вид_отчетности", "необязательная"])
        for x in rows:
            w.writerow([x["row"], x["name"], x["rsbu"], x["msfo"], x["type_col"],
                        "да" if x["optional"] else ""])

    msfo_count = sum(1 for x in rows if x["msfo"])
    print(f"строк со ссылкой: {len(rows)}")
    print(f"из них с МСФО (type=4): {msfo_count}")
    print(f"необязательные (с 128-й): {sum(1 for x in rows if x['optional'])}")
    print(f"сохранено: {HTML_OUT}, {TSV_OUT}, {CSV_OUT}")


if __name__ == "__main__":
    main()
