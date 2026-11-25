"""Постоянный реестр эмитентов: имя в таблице -> карточка e-disclosure и ИНН.

Зачем нужен
-----------
Таблица ВДО живёт в Google Sheets и обновляется вручную: строки вставляются
и удаляются, поэтому привязка «номер строки -> компания» ломается при каждом
обновлении. Реестр хранит соответствие по **имени эмитента** и переживает
сдвиги строк.

Файл: data/issuer_registry.json
    {"Селигдар": {"company_id": 12557, "inn": "1402047184",
                  "source": "table|search|manual", "note": "..."}}
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from src.sheet_schema import COL_INN, COL_LINK, COL_NAME

REGISTRY = Path("data/issuer_registry.json")


def norm(name: str) -> str:
    """Ключ реестра: без кавычек, лишних пробелов и регистра."""
    s = str(name or "").replace("«", '"').replace("»", '"')
    s = re.sub(r'["\u201c\u201d]', " ", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def digits(value) -> str:
    """ИНН из ячейки: число может прийти как 5607019523.0 или с табуляцией."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return re.sub(r"\D", "", str(value))


def load(path: Path = REGISTRY) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def save(registry: dict, path: Path = REGISTRY) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = dict(sorted(registry.items(), key=lambda kv: kv[0]))
    path.write_text(json.dumps(ordered, ensure_ascii=False, indent=1), encoding="utf-8")


def get(registry: dict, name: str) -> dict:
    return registry.get(norm(name), {})


def put(registry: dict, name: str, company_id: int | None = None,
        inn: str | None = None, source: str = "table", note: str = "") -> None:
    key = norm(name)
    if not key:
        return
    entry = registry.setdefault(key, {})
    entry["name"] = str(name).strip()
    if company_id:
        entry["company_id"] = int(company_id)
    if inn:
        entry["inn"] = digits(inn)
    entry.setdefault("source", source)
    if note:
        entry["note"] = note


def rebuild_from_workbook(workbook: Path, registry: dict) -> dict:
    """Дополнить реестр тем, что уже есть в таблице (ссылки и ИНН)."""
    import openpyxl

    wb = openpyxl.load_workbook(workbook)
    ws = wb["Основной лист"]
    last = max((r for r in range(2, ws.max_row + 1) if ws.cell(r, COL_NAME).value), default=1)

    added = 0
    for r in range(2, last + 1):
        name = ws.cell(r, COL_NAME).value
        if not name:
            continue
        link = ws.cell(r, COL_LINK).hyperlink.target if ws.cell(r, COL_LINK).hyperlink else None
        cid = None
        if link and "files.aspx" in link:
            m = re.search(r"id=(\d+)", link)
            cid = int(m.group(1)) if m else None
        inn = digits(ws.cell(r, COL_INN).value)

        before = dict(get(registry, name))
        if cid or inn:
            put(registry, name, company_id=cid, inn=inn, source="table")
            after = get(registry, name)
            if after != before:
                added += 1
    return {"updated": added}


if __name__ == "__main__":
    import sys

    wb_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("ВДО отчетность Рабочая таблица.xlsx")
    reg = load()
    stats = rebuild_from_workbook(wb_path, reg)
    save(reg)
    print(f"реестр: {len(reg)} записей (обновлено {stats['updated']})")
    without_id = [k for k, v in reg.items() if not v.get("company_id")]
    without_inn = [k for k, v in reg.items() if not v.get("inn")]
    print(f"без карточки: {len(without_id)} | без ИНН: {len(without_inn)}")
