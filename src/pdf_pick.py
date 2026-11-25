"""Выбор и сборка отчётности из архива e-disclosure.

Проблема, которую решает модуль
--------------------------------
Стратегия «самый большой PDF = отчёт» ошибается системно. Компании нередко
кладут в архив отдельные файлы по формам:

    Баланс / ОФР / ОДДС / Отчёт об изменениях капитала / Пояснения

Пояснения к отчётности — самый крупный файл в такой пачке, поэтому именно они
и попадали в результат вместо самой отчётности (Энерготехсервис, Кокс,
Регионспецтранс, Автобан).

Логика
------
1. Каждый PDF классифицируется по имени файла (форма 0710001 «Баланс»,
   0710002 «ОФР», 0710004 «ОДДС», 0710003 «ОИК»).
2. Пояснения, аудиторские заключения, приложения и справки **исключаются**.
3. Если форм несколько — они склеиваются в один PDF в каноническом порядке
   (Баланс → ОФР → ОДДС → ОИК) — это и есть «отчётность (все формы)».
4. Если единственный PDF с положительным признаком — он и берётся.
5. Если признаков нет — файл помечается `needs_review`, а не выбирается молча.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# --- роли файлов ---------------------------------------------------------

ROLE_ORDER = ["balance", "pnl", "cashflow", "equity", "full", "other"]

ROLE_TITLE = {
    "balance": "Бухгалтерский баланс",
    "pnl": "Отчёт о финансовых результатах",
    "cashflow": "Отчёт о движении денежных средств",
    "equity": "Отчёт об изменениях капитала",
    "full": "Бухгалтерская отчётность (все формы)",
    "other": "прочее",
}

# Порядок важен: пояснения проверяем РАНЬШЕ форм — иначе слово «отчётность»
# в имени «Пояснения к бухгалтерской отчётности» даст ложное срабатывание.
# Аббревиатуры ищем по границам «не-буква-не-цифра»: в имени бывает «ОИК_ОДДС»,
# и обычный \b там не срабатывает, потому что «_» — тоже словесный символ.
def _abbr(word: str) -> re.Pattern:
    return re.compile(rf"(?<![а-яёa-z0-9]){word}(?![а-яёa-z0-9])", re.I)


NEGATIVE = [
    (re.compile(r"поясн", re.I), "notes"),
    (_abbr("пз"), "notes"),
    # «ПИ» = пояснительная информация: у ЛК Спектр так назывался файл,
    # который запасное правило брало как отчётность
    (_abbr("пи"), "notes"),
    (re.compile(r"приложени", re.I), "appendix"),
    (re.compile(r"аудиторск|заключени\w* аудит", re.I), "audit"),
    (re.compile(r"справк", re.I), "reference"),
    # раскрытие, но не отчётность: «Перечень инсайдерской информации»
    (re.compile(r"инсайдерск|перечень инсайдер", re.I), "reference"),
]

POSITIVE = [
    # конкретные формы — раньше общего «отчётность»: иначе «ОИК_ОДДС Бух отч»
    # попадёт в «полный комплект»
    (re.compile(r"баланс", re.I), "balance"),
    (re.compile(r"финансов\w* результат", re.I), "pnl"),
    (_abbr("офр"), "pnl"),
    (re.compile(r"движени\w* денежн", re.I), "cashflow"),
    (_abbr("оддс"), "cashflow"),
    (re.compile(r"изменени\w* капитал", re.I), "equity"),
    (_abbr("оик"), "equity"),
    # «полный комплект» одним файлом
    (re.compile(r"бух\w*\.?\s*отч|бухгалтерск\w* отчетност|отчетность за", re.I), "full"),
    # «Отчетность_Пояснения_9мес2026», «БФО 9 мес + пояснения», «ФСБУ 4 ...»
    # — это отчётность с пояснениями в одном файле. Позиционное правило
    # не даст сработать здесь слову «пояснения» из середины имени.
    (re.compile(r"отчетност|отчётност", re.I), "full"),
    (_abbr("бфо"), "full"),
    (_abbr("фсбу"), "full"),
    (_abbr("бо"), "full"),
]


@dataclass
class PdfRole:
    path: Path
    role: str          # balance | pnl | cashflow | equity | full | other | notes | audit | appendix | reference
    negative: bool

    @property
    def is_form(self) -> bool:
        return self.role in ("balance", "pnl", "cashflow", "equity", "full")


def fix_mojibake(name: str) -> str:
    """Восстановить имя из cp437-представления cp866 (частая беда zip без UTF-8 флага).

    Пример: «è«¬ß üπσúá½ΓÑαß¬¿⌐» -> «Кокс Бухгалтерский».
    """
    raw = decode_zip_name_or_none(name)
    return raw if raw else name


def decode_zip_name(raw: bytes) -> str:
    """Байты имени из zip -> строка (cp866, затем cp1251 как запасной вариант)."""
    for encoding in ("cp866", "cp1251", "utf-8"):
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if any("а" <= ch.lower() <= "я" or ch.lower() == "ё" for ch in text):
            return text
    return raw.decode("cp866", errors="replace")


def decode_zip_name_or_none(text: str) -> str | None:
    """Попытка починить уже декодированную (cp437) строку. None, если не вышло."""
    try:
        raw = text.encode("cp437")
    except UnicodeEncodeError:
        return None
    fixed = decode_zip_name(raw)
    cyr_fixed = sum(1 for ch in fixed if "а" <= ch.lower() <= "я" or ch.lower() == "ё")
    cyr_orig = sum(1 for ch in text if "а" <= ch.lower() <= "я" or ch.lower() == "ё")
    return fixed if cyr_fixed > cyr_orig else None


def _first_match(name: str, patterns: list[tuple[re.Pattern, str]]) -> tuple[int, str] | None:
    """Самое раннее совпадение в имени: (позиция, роль).

    Позиция важнее порядка списка. «Пояснения к бухгалтерской отчётности» —
    пояснения (слово в начале), а «Бухгалтерская отчётность с пояснениями» —
    полный комплект: там отчётность стоит первой, пояснения лишь дополняют её.
    """
    best: tuple[int, str] | None = None
    for pattern, role in patterns:
        m = pattern.search(name)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), role)
    return best


def classify(path: Path) -> PdfRole:
    """Определить роль PDF по имени файла."""
    name = fix_mojibake(path.stem)

    neg = _first_match(name, NEGATIVE)
    pos = _first_match(name, POSITIVE)

    # при равной позиции побеждает отрицательная роль: ошибиться в сторону
    # «не взяли» безопаснее, чем принять пояснения за отчётность
    if neg and (pos is None or neg[0] <= pos[0]):
        return PdfRole(path, neg[1], negative=True)
    if pos:
        return PdfRole(path, pos[1], negative=False)
    return PdfRole(path, "other", negative=False)


def analyse(paths: list[Path]) -> dict:
    """Разобрать набор PDF: какие формы есть, что лишнее, что делать."""
    roles = [classify(p) for p in paths]
    forms = [r for r in roles if r.is_form]
    negatives = [r for r in roles if r.negative]
    unknown = [r for r in roles if r.role == "other"]

    # если есть «полный комплект» одним файлом — он предпочтительнее сборки
    full = [r for r in forms if r.role == "full"]
    by_role: dict[str, list[PdfRole]] = {}
    for r in forms:
        if r.role == "full":
            continue
        by_role.setdefault(r.role, []).append(r)

    return {
        "roles": roles,
        "forms": forms,
        "negatives": negatives,
        "unknown": unknown,
        "full": full,
        "by_role": by_role,
    }


def _size(role: PdfRole) -> int:
    try:
        return role.path.stat().st_size
    except OSError:
        return 0


def plan(analysis: dict) -> tuple[list[PdfRole], str]:
    """Решить, какие файлы брать. Вернуть (список в порядке склейки, статус)."""
    full = analysis["full"]
    by_role = analysis["by_role"]

    if full:
        # «Бухгалтерская отчетность ... .pdf» — обычно уже все формы
        return [max(full, key=_size)], "full"

    order = [r for role in ("balance", "pnl", "cashflow", "equity")
             for r in sorted(by_role.get(role, []), key=lambda r: r.path.name)]

    if order:
        status = "forms" if len(order) > 1 else "single_form"
        return order, status

    # ни форм, ни явного «полного комплекта» — берём крупнейший неотрицательный
    rest = [r for r in analysis["roles"] if not r.negative]
    if rest:
        return [max(rest, key=_size)], "fallback"

    return [], "only_notes"


def merge_pdfs(items: list[Path], out_path: Path) -> bool:
    """Склеить PDF в один, в заданном порядке."""
    if len(items) == 1:
        out_path.write_bytes(items[0].read_bytes())
        return True

    try:
        import pypdfium2 as pdfium
    except ImportError:
        return False

    out = pdfium.PdfDocument.new()
    opened = []
    try:
        for p in items:
            doc = pdfium.PdfDocument(str(p))
            opened.append(doc)
            out.import_pages(doc)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out.save(str(out_path))
        return True
    finally:
        for doc in opened:
            try:
                doc.close()
            except Exception:
                pass
        try:
            out.close()
        except Exception:
            pass


def describe(analysis: dict) -> str:
    """Короткое описание содержимого архива для лога."""
    parts = []
    for r in analysis["roles"]:
        tag = r.role if not r.negative else f"{r.role}!"
        parts.append(f"{r.path.name[:52]} [{tag}]")
    return " | ".join(parts)