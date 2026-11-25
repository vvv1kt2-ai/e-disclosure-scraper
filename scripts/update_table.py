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
       data/ratings_cache.json           — кэш рейтингов по ИНН (не снимок отчёта)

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
import re
import sys
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import issuer_registry as reg  # noqa: E402
from src import ratings_store as rs  # noqa: E402
from src.ratings_cbr import CbrRatings  # noqa: E402
from src.xlsx_patch import patch_links  # noqa: E402
from src.sheet_schema import COL_INN, COL_LINK, COL_NAME, COL_RATING, COL_REPORT_TYPE  # noqa: E402

WB = Path("ВДО отчетность Рабочая таблица.xlsx")
WB_OUT = Path("ВДО отчетность Рабочая таблица (заполнено).xlsx")
URLS_OUT = Path("urls.csv")
HTML_OUT = Path("для_вставки_ссылки.html")
XLSX_OUT = Path("для_вставки_ссылки.xlsx")
TSV_OUT = Path("для_вставки_ссылки.tsv")
REVIEW_OUT = Path("data/link_review.csv")

SHEET = "Основной лист"
BASE = "https://www.e-disclosure.ru/portal/files.aspx"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

# Строка-маркер раздела, а не эмитент
MARKER_NAMES = {"факультатив"}


# ─────────────────────────── чтение таблицы ────────────────────────────

def read_table() -> tuple[list[dict], object]:
    wb = openpyxl.load_workbook(WB)
    ws = wb[SHEET]
    last = max((r for r in range(2, ws.max_row + 1) if ws.cell(r, COL_NAME).value), default=1)

    rows = []
    for r in range(2, last + 1):
        name = ws.cell(r, COL_NAME).value
        if not name:
            continue
        name = str(name).strip()
        link = ws.cell(r, COL_LINK).hyperlink.target if ws.cell(r, COL_LINK).hyperlink else None
        cid = None
        if link and "files.aspx" in link:
            m = re.search(r"id=(\d+)", link)
            cid = int(m.group(1)) if m else None
        rows.append({
            "row": r,
            "name": name,
            "inn": reg.digits(ws.cell(r, COL_INN).value),
            "company_id": cid,
            "link": link or "",
            "rating_cell": str(ws.cell(r, COL_RATING).value or "").strip(),
            "report_type": str(ws.cell(r, COL_REPORT_TYPE).value or "").strip(),
            "is_marker": reg.norm(name) in MARKER_NAMES,
        })
    return rows, wb


# ─────────────────────────── рейтинги ────────────────────────────

def collect_ratings(rows: list[dict], refresh: bool, force: bool = False) -> dict:
    """Рейтинги по ИНН. Кэш переиспользуется, если проверен сегодня.

    Кэш живёт в `data/ratings_cache.json` и ключуется по ИНН; снимок по
    строкам для отчётов пишет `collect_ratings.py` в `data/ratings.json`.
    Раньше обе роли делили один файл, и потребители падали.

    `refresh=False` (`--no-ratings`) означает «только из кэша»: в сеть не
    уходит ни один запрос, а ИНН, которого в кэше нет, помечается
    `not_checked`. Раньше такие ИНН всё равно ставились в очередь.
    """
    cache = rs.load_cache()

    today = dt.date.today()
    stamp = today.isoformat()
    result: dict[str, dict] = {}
    to_fetch = []
    for item in rows:
        inn = item["inn"]
        if not inn:
            result[item["name"]] = {"status": "no_inn", "summary": "", "nearest_review": ""}
            continue
        cached = cache.get(inn)
        if not refresh:
            result[item["name"]] = cached or {
                "status": "not_checked", "summary": "", "nearest_review": "",
                "days_left": None,
            }
            continue
        if cached is not None and not force and cached.get("checked") == stamp:
            result[item["name"]] = cached
        else:
            to_fetch.append(inn)

    if to_fetch:
        print(f"запрос рейтингов в ЦБ: {len(set(to_fetch))} ИНН")
        with CbrRatings() as cbr:
            for inn in dict.fromkeys(to_fetch):
                cache[inn] = rs.entry_from(cbr.fetch(inn), checked=today)

        for item in rows:
            if item["inn"] and item["inn"] in cache:
                result[item["name"]] = cache[item["inn"]]

        rs.save_cache(cache)

    return result


# Правка XML листа — в src/xlsx_patch.py (одна копия на оба скрипта)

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
    ratings_mode = ap.add_mutually_exclusive_group()
    ratings_mode.add_argument("--no-ratings", action="store_true",
                              help="не обновлять рейтинги: только из кэша, без запросов в ЦБ")
    ratings_mode.add_argument("--force-ratings", action="store_true",
                              help="перезапросить рейтинги, даже если проверены сегодня")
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

    built = patch_links(WB, WB_OUT, SHEET, targets) if targets else WB_OUT
    if not targets:
        print("все ссылки уже на месте — копия не требуется")

    # 3) рейтинги
    ratings = collect_ratings(rows, refresh=not args.no_ratings, force=args.force_ratings)

    # 4) выгрузки
    n_urls = write_urls(rows)
    filled, total = write_for_sheets(rows, ratings)
    problems = write_review(rows)

    with_rating = sum(1 for v in ratings.values() if v.get("summary"))
    not_checked = sum(1 for v in ratings.values() if v.get("status") == "not_checked")
    print(f"\nэмитентов в таблице: {total}")
    print(f"  в таблице было пусто: {len(targets)} | с карточкой после сборки: {filled}")
    print(f"  рейтинг найден: {with_rating} | нет: {total - with_rating - not_checked}")
    if not_checked:
        print(f"  не проверялись (--no-ratings, нет в кэше): {not_checked}")
    print(f"  требуют внимания: {problems} (data/link_review.csv)")
    print(f"\nсохранено:")
    print(f"  {URLS_OUT} — {n_urls} строк")
    print(f"  {built}")
    print(f"  {XLSX_OUT}, {HTML_OUT}, {TSV_OUT}")
    print(f"  {rs.CACHE_PATH}")


if __name__ == "__main__":
    main()
