"""Колонки листа «Основной лист» — в одном месте.

Индексы были зашиты числами в семи файлах: сдвиг колонки в книге требовал
правки в каждом, а разъехавшиеся значения давали молча неверные данные
(ровно так уже вышло с номерами строк в `edisclosure_facts.json`).
"""
from __future__ import annotations

SHEET_NAME = "Основной лист"
BASE_URL = "https://www.e-disclosure.ru/portal/files.aspx"
FIRST_DATA_ROW = 2

COL_NO = 1             # A — номер по порядку
COL_RESPONSIBLE = 2    # B — ответственный
COL_NAME = 3           # C — эмитент
COL_INN = 5            # E — ИНН
COL_LINK = 6           # F — ссылка на карточку e-disclosure
COL_INDUSTRY = 7       # G — отрасль
COL_RATING = 8         # H — рейтинг «как вёл аналитик»
COL_REPORT_TYPE = 10   # J — вид отчётности (РСБУ / МСФО)


def card_url(company_id: int) -> str:
    """Ссылка на карточку отчётности (РСБУ) по id эмитента."""
    return f"{BASE_URL}?id={company_id}&type=3"
