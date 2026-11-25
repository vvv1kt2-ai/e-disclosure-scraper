"""Обновление данных по рабочей таблице ВДО: ссылки, ИНН, рейтинги.

Один прогон делает всё, что нужно после правки таблицы:

  1. читает «ВДО отчетность Рабочая таблица.xlsx»;
  2. подставляет ссылки на карточки e-disclosure и ИНН из постоянного реестра
     (привязка по имени эмитента, поэтому сдвиг строк не мешает);
  3. при `--search` доискивает в браузере тех, кого нет в реестре;
  4. собирает действующие рейтинги всех агентств из реестра ЦБ;
  5. пишет:
       urls.csv                          — список для скачивания отчётности
       «... (заполнено).xlsx»            — копия таблицы с заполненным столбцом F
       «для_вставки_ссылки.html/.tsv»    — колонки для вставки в Google Sheets
       data/link_review.csv              — что осталось сверить руками

Примеры:
    python scripts/update_table.py                 # обычное обновление
    python scripts/update_table.py --no-ratings    # только ссылки, рейтинги из кэша
    python scripts/update_table.py --search        # доискать новых в браузере
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import html
import json
import os
import re
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import issuer_registry as reg  # noqa: E402
from src.ratings_cbr import CbrRatings  # noqa: E402

WB = Path("ВДО отчетность Рабочая таблица.xlsx")
WB_OUT = Path("ВДО отчетность Рабочая таблица (заполнено).xlsx")
URLS_OUT = Path("urls.csv")
HTML_OUT = Path("для_вставки_ссылки.html")
XLSX_OUT = Path("для_вставки_ссылки.xlsx")
TSV_OUT = Path("для_вставки_ссылки.tsv")
REVIEW_OUT = Path("data/link_review.csv")
RATINGS_CACHE = Path("data/ratings.json")

SHEET = "Основной лист"
BASE = "https://www.e-disclosure.ru/portal/files.aspx"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

# Строка-маркер раздела, а не эмитент
MARKER_NAMES = {"факультатив"}


# ─────────────────────────── чтение таблицы ────────────────────────────

def read_table() -> tuple[list[dict], object]:
    wb = openpyxl.load_workbook(WB)
    ws = wb[SHEET]
    last = max((r for r in range(2, ws.max_row + 1) if ws.cell(r, 3).value), default=1)

    rows = []
    for r in range(2, last + 1):
        name = ws.cell(r, 3).value
        if not name:
            continue
        name = str(name).strip()
        link = ws.cell(r, 6).hyperlink.target if ws.cell(r, 6).hyperlink else None
        cid = None
        if link and "files.aspx" in link:
            m = re.search(r"id=(\d+)", link)
            cid = int(m.group(1)) if m else None
        rows.append({
            "row": r,
            "name": name,
            "inn": reg.digits(ws.cell(r, 5).value),
            "company_id": cid,
            "link": link or "",
            "rating_cell": str(ws.cell(r, 8).value or "").strip(),
            "report_type": str(ws.cell(r, 10).value or "").strip(),
            "is_marker": reg.norm(name) in MARKER_NAMES,
        })
    return rows, wb


# ─────────────────────────── рейтинги ────────────────────────────

def collect_ratings(rows: list[dict], refresh: bool, force: bool = False) -> dict:
    """Рейтинги по ИНН. Кэш переиспользуется, если проверен сегодня."""
    cache: dict = {}
    if RATINGS_CACHE.exists():
        cache = json.loads(RATINGS_CACHE.read_text(encoding="utf-8"))

    today = dt.date.today().isoformat()
    result: dict[str, dict] = {}
    to_fetch = []
    for item in rows:
        inn = item["inn"]
        if not inn:
            result[item["name"]] = {"status": "no_inn", "summary": "", "nearest_review": ""}
            continue
        cached = cache.get(inn)
        fresh = bool(cached) and cached.get("checked") == today
        if not force and (not refresh or fresh) and cached is not None:
            result[item["name"]] = cached
        else:
            to_fetch.append(inn)

    if to_fetch:
        print(f"запрос рейтингов в ЦБ: {len(set(to_fetch))} ИНН")
        with CbrRatings() as cbr:
            for inn in dict.fromkeys(to_fetch):
                res = cbr.fetch(inn)
                agencies = [{
                    "agency": a.agency, "value": a.value, "outlook": a.outlook,
                    "date": a.date.isoformat(), "review": a.review_date.isoformat(),
                    "score": a.score,
                } for a in res.agencies]
                bonds = [{
                    "agency": a.agency, "value": a.value, "outlook": a.outlook,
                    "date": a.date.isoformat(), "review": a.review_date.isoformat(),
                    "score": a.score,
                } for a in res.bond_agencies]
                nearest = res.nearest_review.isoformat() if res.nearest_review else ""
                cache[inn] = {
                    "inn": inn,
                    "agencies": agencies,
                    "bond_agencies": bonds,
                    "level": res.level,
                    "summary": res.summary(),
                    "nearest_review": nearest,
                    "days_left": (res.nearest_review - dt.date.today()).days if nearest else None,
                    "status": "ok" if res.effective else "empty",
                    "checked": today,
                }

        for item in rows:
            if item["inn"] and item["inn"] in cache:
                result[item["name"]] = cache[item["inn"]]

        RATINGS_CACHE.parent.mkdir(parents=True, exist_ok=True)
        RATINGS_CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")

    return result


# ─────────────────────────── правка xlsx ────────────────────────────

def _sheet_part(zf: zipfile.ZipFile, sheet_name: str) -> tuple[str, str]:
    wb = zf.read("xl/workbook.xml").decode("utf-8")
    rels = zf.read("xl/_rels/workbook.xml.rels").decode("utf-8")
    m = re.search(rf'<sheet [^>]*name="{re.escape(sheet_name)}"[^>]*r:id="([^"]+)"', wb)
    if not m:
        raise RuntimeError(f"лист {sheet_name} не найден")
    rid = m.group(1)
    m2 = re.search(rf'<Relationship [^>]*Id="{rid}"[^>]*Target="([^"]+)"', rels)
    target = m2.group(1).lstrip("/")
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


def _set_cell(sheet_xml: str, ref: str, text: str, style: str, sst_index: int | None) -> str:
    if sst_index is None:
        payload = (f'<c r="{ref}" s="{style}" t="inlineStr">'
                   f'<is><t xml:space="preserve">{escape(text)}</t></is></c>')
    else:
        payload = f'<c r="{ref}" s="{style}" t="s"><v>{sst_index}</v></c>'

    pattern = rf'<c r="{ref}"[^>]*?(?:/>|>.*?</c>)'
    if re.search(pattern, sheet_xml, re.S):
        return re.sub(pattern, payload, sheet_xml, count=1, flags=re.S)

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
    base = len(re.findall(r"<si>|<si ", sst_xml))
    items = "".join(f'<si><t xml:space="preserve">{escape(t)}</t></si>' for t in texts)
    new_xml = sst_xml.replace("</sst>", items + "</sst>")

    def bump(match: re.Match) -> str:
        head = match.group(0)
        for attr in ("count", "uniqueCount"):
            head = re.sub(rf'{attr}="(\d+)"',
                          lambda m: f'{attr}="{int(m.group(1)) + len(texts)}"', head, count=1)
        return head

    new_xml = re.sub(r"<sst[^>]*>", bump, new_xml, count=1)
    return new_xml, list(range(base, base + len(texts)))


def patch_links(targets: list[tuple[int, str, str]]) -> Path:
    """Проставить ссылки в столбец F, не пересохраняя книгу целиком.

    openpyxl при полном сохранении теряет диаграммы и кэш сводной таблицы,
    поэтому правится только XML листа: ячейки + sharedStrings + hyperlinks.
    """
    tmp_out = WB_OUT.with_suffix(".tmp.xlsx")
    with zipfile.ZipFile(WB) as zin:
        part, rels_part = _sheet_part(zin, SHEET)
        sheet = zin.read(part).decode("utf-8")
        rels = zin.read(rels_part).decode("utf-8") if rels_part in zin.namelist() else (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            "</Relationships>")

        existing: dict[str, str] = {}
        for tag in re.findall(r"<hyperlink [^>]*/>", sheet):
            rid_m = re.search(r'r:id="([^"]+)"', tag)
            ref_m = re.search(r'ref="([^"]+)"', tag)
            if rid_m and ref_m:
                existing[ref_m.group(1)] = rid_m.group(1)

        used_ids = set(re.findall(r'Id="([^"]+)"', rels))
        new_links: list[str] = []
        new_rels: list[str] = []

        sst_part = "xl/sharedStrings.xml"
        sst = zin.read(sst_part).decode("utf-8") if sst_part in zin.namelist() else ""
        sst_new, sst_idx = (_append_shared_strings(sst, [f" {t}" for _, t, _ in targets])
                            if sst else ("", []))

        for i, (row, text, url) in enumerate(targets):
            ref = f"F{row}"
            style = _cell_style(sheet, ref)
            sheet = _set_cell(sheet, ref, f" {text}", style, sst_idx[i] if sst_idx else None)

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

    try:
        os.replace(tmp_out, WB_OUT)
        return WB_OUT
    except PermissionError:
        print(f"! «{WB_OUT.name}» занят другой программой — результат в «{tmp_out.name}»")
        return tmp_out


# ─────────────────────────── выгрузки ────────────────────────────

def write_urls(rows: list[dict]) -> int:
    out = []
    for item in rows:
        if item["is_marker"] or not item["company_id"]:
            continue
        out.append((item["name"], f"{BASE}?id={item['company_id']}&type=3"))
    with URLS_OUT.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["url", "name"])
        for name, url in out:
            w.writerow([url, name])
    return len(out)


def write_for_sheets(rows: list[dict], ratings: dict) -> tuple[int, int]:
    """Три формата для вставки: xlsx (гиперссылки), HTML (гиперссылки), TSV (значения)."""
    head = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<title>ВДО: ссылки и рейтинги для вставки</title>
<style>
 body{font:14px/1.45 -apple-system,Segoe UI,Roboto,Arial,sans-serif;margin:24px;color:#111}
 h1{font-size:18px;margin:0 0 6px}
 p.note{color:#555;margin:0 0 14px}
 table{border-collapse:collapse}
 th,td{border:1px solid #c9d3dd;padding:5px 9px;text-align:left;white-space:nowrap}
 th{background:#ddebf7;font-weight:600}
 a{color:#0b57d0}
 td.num{text-align:right}
</style></head><body>
<h1>ВДО: ссылки и рейтинги</h1>
<p class="note">Скопируйте нужный столбец и вставьте в Google Sheets — ссылки перенесутся
как рабочие гиперссылки. Порядок строк совпадает с листом «Основной лист».</p>
<table>
<tr><th>Строка</th><th>Эмитент</th><th>Ссылка на E-disclosure</th><th>Рейтинги (все агентства)</th><th>Ближайший пересмотр</th><th>Дней</th></tr>
"""
    body = []
    for item in rows:
        r = ratings.get(item["name"], {})
        url = f"{BASE}?id={item['company_id']}&type=3" if item["company_id"] else ""
        label = html.escape(item["name"])
        link_cell = f'<a href="{html.escape(url)}">{label}</a>' if url else ""
        review = r.get("nearest_review") or ""
        days = r.get("days_left")
        body.append(
            f'<tr><td>{item["row"]}</td><td>{label}</td><td>{link_cell}</td>'
            f'<td>{html.escape(r.get("summary", "") or "")}</td>'
            f'<td>{review}</td><td class="num">{days if days is not None else ""}</td></tr>')
    HTML_OUT.write_text(head + "\n".join(body) + "\n</table></body></html>", encoding="utf-8")

    with TSV_OUT.open("w", encoding="utf-8", newline="") as f:
        f.write("Строка\tЭмитент\tСсылка на E-disclosure\tРейтинги (все агентства)\tБлижайший пересмотр\tДней\n")
        for item in rows:
            r = ratings.get(item["name"], {})
            url = f"{BASE}?id={item['company_id']}&type=3" if item["company_id"] else ""
            link = f'=HYPERLINK("{url}";"{item["name"]}")' if url else ""
            days = r.get("days_left")
            f.write(f'{item["row"]}\t{item["name"]}\t{link}\t{r.get("summary","") or ""}\t'
                    f'{r.get("nearest_review","") or ""}\t{days if days is not None else ""}\n')

    # xlsx: копирование из Excel в Google Sheets сохраняет гиперссылки и формат
    wb = openpyxl.Workbook()
    sh = wb.active
    sh.title = "для вставки"
    headers = ["Строка", "Эмитент", "Ссылка на E-disclosure",
               "Рейтинги (все агентства)", "Ближайший пересмотр", "Дней"]
    sh.append(headers)
    fill = PatternFill("solid", fgColor="DDEBF7")
    for c in range(1, len(headers) + 1):
        sh.cell(1, c).font = Font(bold=True)
        sh.cell(1, c).fill = fill
        sh.cell(1, c).alignment = Alignment(wrap_text=True, vertical="center")

    for item in rows:
        r = ratings.get(item["name"], {})
        url = f"{BASE}?id={item['company_id']}&type=3" if item["company_id"] else ""
        review = r.get("nearest_review") or ""
        sh.append([
            item["row"], item["name"], item["name"] if url else "",
            r.get("summary", "") or "",
            dt.date.fromisoformat(review) if review else "",
            r.get("days_left") if r.get("days_left") is not None else "",
        ])
        if url:
            sh.cell(sh.max_row, 3).hyperlink = url
            sh.cell(sh.max_row, 3).style = "Hyperlink"
        if review:
            sh.cell(sh.max_row, 5).number_format = "DD.MM.YYYY"
        days = r.get("days_left")
        if days is not None and days <= 30:
            sh.cell(sh.max_row, 6).fill = PatternFill("solid", fgColor="FFF2CC")

    for i, w in enumerate([8, 30, 34, 62, 16, 8], 1):
        sh.column_dimensions[get_column_letter(i)].width = w
    sh.freeze_panes = "A2"
    sh.auto_filter.ref = f"A1:F{sh.max_row}"
    try:
        wb.save(XLSX_OUT)
    except PermissionError:
        alt = XLSX_OUT.with_name(XLSX_OUT.stem + "_новый.xlsx")
        wb.save(alt)
        print(f"! «{XLSX_OUT.name}» занят — сохранено как «{alt.name}»")

    filled = sum(1 for x in rows if x["company_id"])
    return filled, len(rows)


def write_review(rows: list[dict]) -> int:
    """Что осталось без ссылки или требует проверки."""
    problems = []
    for item in rows:
        if item["is_marker"]:
            continue
        if not item["company_id"]:
            note = reg.get(reg.load(), item["name"]).get("note", "")
            problems.append((item["row"], item["name"], "нет карточки", note))
        elif item["link"] and "e-disclosure.ru" not in item["link"]:
            problems.append((item["row"], item["name"], "ссылка не на e-disclosure",
                             item["link"][:70]))
    with REVIEW_OUT.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["строка", "эмитент", "статус", "комментарий"])
        w.writerows(problems)
    return len(problems)


# ─────────────────────────── поиск в браузере ────────────────────────────

def search_missing(rows: list[dict], registry: dict) -> int:
    from difflib import SequenceMatcher

    from src.edisclosure_search import EdisclosureSearch

    need = [x for x in rows if not x["company_id"] and not x["is_marker"]]
    if not need:
        return 0

    def core(s: str) -> str:
        s = re.sub(r"\b(ОАО|ПАО|ЗАО|АО|ООО|НАО|ГК)\b", " ", str(s), flags=re.I)
        return re.sub(r'[«»"\s]+', " ", s).strip().lower()

    def score(a: str, b: str) -> float:
        q, c = core(a), core(b)
        if not q or not c:
            return 0.0
        if q == c:
            return 100.0
        if q in c or c in q:
            return 85.0
        return round(60 * SequenceMatcher(None, q, c).ratio(), 1)

    found = 0
    with EdisclosureSearch() as es:
        for item in need:
            queries = [item["name"]] + ([item["inn"]] if item["inn"] else [])
            cands: dict[int, dict] = {}
            for q in queries:
                for c in es.search(q):
                    cands.setdefault(c["id"], c)
            ranked = sorted(cands.values(), key=lambda c: -score(item["name"], c["name"]))
            chosen = None
            for c in ranked[:4]:
                info = es.company_info(c["id"])
                if item["inn"] and info.get("inn") == item["inn"]:
                    chosen = (c, info)
                    break
                if not item["inn"] and not chosen:
                    chosen = (c, info)
            if chosen:
                c, info = chosen
                reg.put(registry, item["name"], company_id=c["id"], inn=info.get("inn", ""),
                        source="search")
                item["company_id"] = c["id"]
                item["inn"] = item["inn"] or info.get("inn", "")
                found += 1
                print(f"  + {item['name']}: id={c['id']} ({c['name'][:40]})")
            else:
                print(f"  ? {item['name']}: не найден")
    return found


# ─────────────────────────── main ────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--search", action="store_true", help="доискать новых в браузере")
    ap.add_argument("--no-ratings", action="store_true", help="не обновлять рейтинги (из кэша)")
    ap.add_argument("--force-ratings", action="store_true", help="перезапросить рейтинги, даже если проверены сегодня")
    args = ap.parse_args()

    rows, _ = read_table()
    registry = reg.load()
    reg.rebuild_from_workbook(WB, registry)

    # 1) добираем карточки и ИНН из реестра
    for item in rows:
        entry = reg.get(registry, item["name"])
        if not item["company_id"] and entry.get("company_id"):
            item["company_id"] = entry["company_id"]
        if not item["inn"] and entry.get("inn"):
            item["inn"] = entry["inn"]

    if args.search:
        print("поиск отсутствующих карточек:")
        search_missing(rows, registry)

    reg.save(registry)

    # 2) ссылки: заполняем только пустые (ручные правки не трогаем)
    targets = []
    for item in rows:
        if item["is_marker"] or not item["company_id"]:
            continue
        if item["link"] and "e-disclosure.ru" in item["link"]:
            continue
        targets.append((item["row"], item["name"], f"{BASE}?id={item['company_id']}&type=3"))

    built = patch_links(targets) if targets else WB_OUT
    if not targets:
        print("все ссылки уже на месте — копия не требуется")

    # 3) рейтинги
    ratings = collect_ratings(rows, refresh=not args.no_ratings, force=args.force_ratings)

    # 4) выгрузки
    n_urls = write_urls(rows)
    filled, total = write_for_sheets(rows, ratings)
    problems = write_review(rows)

    with_rating = sum(1 for v in ratings.values() if v.get("summary"))
    print(f"\nэмитентов в таблице: {total}")
    print(f"  в таблице было пусто: {len(targets)} | с карточкой после сборки: {filled}")
    print(f"  рейтинг найден: {with_rating} | нет: {total - with_rating}")
    print(f"  требуют внимания: {problems} (data/link_review.csv)")
    print(f"\nсохранено:")
    print(f"  {URLS_OUT} — {n_urls} строк")
    print(f"  {built}")
    print(f"  {XLSX_OUT}, {HTML_OUT}, {TSV_OUT}")
    print(f"  {RATINGS_CACHE}")


if __name__ == "__main__":
    main()