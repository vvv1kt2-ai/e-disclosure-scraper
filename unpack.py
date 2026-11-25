"""
unpack.py — Распаковка архивов e-disclosure.ru.

Логика:
1. Находит .zip/.rar в папке downloads/
2. Распаковывает
3. Выбирает самый большой .pdf (считается отчётом)
4. Переименовывает: {Компания}_{период}_{год}.pdf
5. Удаляет архив
6. Логирует результат
"""

import csv
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path(__file__).resolve().parent))
import src.pdf_pick as pdf_pick  # noqa: E402

# Путь к 7-Zip (ищем автоматически)
SEVEN_ZIP_PATHS = [
    r"C:\Program Files\7-Zip\7z.exe",
    r"C:\Program Files (x86)\7-Zip\7z.exe",
]

# Дефектные архивы: отчёт опубликован, но PDF из него не собирается.
# Файл читает scripts/sync_missing.py и дописывает такие компании в missing.csv.
NEEDS_REVIEW = Path("data/needs_review.csv")
NEEDS_REVIEW_FIELDS = ["архив", "эмитент", "период", "причина"]


def _find_7zip() -> str | None:
    """Ищет 7z.exe на системе."""
    for p in SEVEN_ZIP_PATHS:
        if os.path.exists(p):
            return p
    try:
        subprocess.run(["7z", "--help"], capture_output=True, timeout=5)
        return "7z"
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return None


def parse_archive_name(filename: str) -> dict[str, str]:
    """
    Извлекает компанию, период и год из имени архива.

    Примеры:
      "СПМК_6мес_2026.zip" -> {"company": "СПМК", "period": "6мес", "year": "2026"}
    """
    name = Path(filename).stem
    match = re.match(r"^(.+)_(3мес|6мес|9мес|год)_(\d{4})$", name)
    if match:
        return {
            "company": match.group(1),
            "period": match.group(2),
            "year": match.group(3),
        }
    return {"company": name, "period": "unknown", "year": "unknown"}


def _append_needs_review(archive_path: Path, meta: dict, reason: str,
                         path: Path | None = None) -> None:
    """Записать дефектный архив в data/needs_review.csv.

    Раньше статус `needs_review` жил только в выводе и `logs/unpack.log`, а
    `scripts/sync_missing.py` ждал этот файл — цепочка «дефектный архив →
    needs_review.csv → missing.csv» была разорвана в первом звене.

    Сюда же попадает сборка по запасному правилу (`fallback`): файл создаётся,
    но роль его не определена, и это нужно увидеть глазами. `sync_missing.py`
    такие строки в `missing.csv` не переносит — PDF на диске есть.

    Один архив — одна строка. Если вердикт изменился (правила уточнили),
    причина обновляется, а не дублируется.
    """
    path = path or NEEDS_REVIEW
    path.parent.mkdir(parents=True, exist_ok=True)

    rows: list[dict] = []
    if path.exists():
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = [{k: (r.get(k) or "").strip() for k in NEEDS_REVIEW_FIELDS}
                    for r in csv.DictReader(f, delimiter=";")]

    new_row = {
        "архив": archive_path.name,
        "эмитент": meta.get("company", ""),
        "период": f"{meta.get('period', '')} {meta.get('year', '')}".strip(),
        "причина": reason,
    }

    for existing in rows:
        if existing["архив"] == archive_path.name:
            if existing["причина"] == reason:
                return
            existing.update(new_row)
            break
    else:
        rows.append(new_row)

    # Переписываем целиком: utf-8-sig в режиме "a" вставил бы BOM в середину.
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=NEEDS_REVIEW_FIELDS, delimiter=";")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp, path)


def _safe_member_name(info: zipfile.ZipInfo) -> str:
    """Имя файла внутри zip с исправлением кодировки.

    Часть архивов e-disclosure записана без флага UTF-8, а имена — в cp866.
    zipfile в этом случае декодирует байты как cp437, и получается мусор
    вида «è«¬ß üπσúá½ΓÑαß¬á∩». Возвращаем байты и декодируем заново в cp866.
    """
    name = info.filename
    if info.flag_bits & 0x800:      # флаг UTF-8 выставлен — имя корректное
        return name
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:
        return name
    return pdf_pick.decode_zip_name(raw)


def _unique_path(target: Path) -> Path:
    """Свободное имя: «отчёт.pdf» -> «отчёт_2.pdf».

    Без этого два одноимённых PDF из разных папок архива молча затирали друг
    друга: в `dest / Path(name).name` оставался только последний.
    """
    if not target.exists():
        return target
    for i in range(2, 100):
        candidate = target.with_name(f"{target.stem}_{i}{target.suffix}")
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"не удалось подобрать имя для {target.name}")


def extract_zip(archive_path: Path, dest: Path) -> list[Path]:
    """Распаковывает zip-архив (с исправлением кодировки имён)."""
    extracted = []
    with zipfile.ZipFile(archive_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = _safe_member_name(info)
            target = _unique_path(dest / Path(name).name)   # без вложенных папок
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                dst.write(src.read())
            extracted.append(target)
    return extracted


def extract_rar(archive_path: Path, dest: Path) -> list[Path]:
    """Распаковывает rar/7z-архив через 7-Zip (имена в UTF-8)."""
    seven_zip = _find_7zip()
    if not seven_zip:
        raise RuntimeError(
            "7-Zip не найден. Установите 7-Zip: https://7-zip.org/"
        )

    result = subprocess.run(
        [seven_zip, "x", str(archive_path), f"-o{dest}", "-y", "-sccUTF-8"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )

    if result.returncode != 0:
        raise RuntimeError(f"7-Zip ошибка: {result.stderr.strip() or result.stdout.strip()}")

    # 7-Zip сохраняет структуру папок — поднимаем файлы наверх
    files = [f for f in dest.rglob("*") if f.is_file()]
    return files


OFFICE_EXTS = {".xlsx", ".xls", ".docx", ".doc", ".rtf", ".ods", ".odt"}
X2T_CANDIDATES = [
    r"C:/Program Files/ONLYOFFICE/DesktopEditors/converter/x2t.exe",
    r"C:/Program Files (x86)/ONLYOFFICE/DesktopEditors/converter/x2t.exe",
]


def _find_x2t() -> str | None:
    """Конвертер ONLYOFFICE: xlsx/docx -> PDF."""
    for path in X2T_CANDIDATES:
        if Path(path).exists():
            return path
    return shutil.which("x2t")


def convert_office_to_pdf(files: list[Path], dest: Path) -> list[Path]:
    """Сконвертировать офисные формы в PDF (бывает, что отчётность только в xlsx).

    Имена сохраняются, поэтому роли (Баланс / ОФР / ОДДС / ОИК) определяются
    по исходным названиям файлов.
    """
    x2t = _find_x2t()
    if not x2t:
        return []

    out: list[Path] = []
    for src in files:
        target = dest / f"{src.stem}.pdf"
        try:
            subprocess.run([x2t, str(src), str(target)], capture_output=True,
                           timeout=180)
        except (OSError, subprocess.SubprocessError):
            continue
        if target.exists() and target.stat().st_size > 0:
            out.append(target)
    return out


def unpack_archive(
    archive_path: Path,
    downloads_dir: Path,
    delete_archive: bool = True,
    log_file: Path | None = None,
) -> dict:
    """
    Распаковывает один архив и переименовывает файлы.

    Возвращает dict со статусом, извлечёнными и отброшенными файлами.
    """
    result: dict = {
        "archive": archive_path.name,
        "extracted": [],
        "skipped": [],
        "status": "ok",
        "error": None,
    }

    meta = parse_archive_name(archive_path.name)
    log_lines: list[str] = [f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {archive_path.name}"]

    # Свой каталог на каждый архив. Общий `_tmp_unpack` был опасен: после
    # убитого прогона в нём оставались файлы, и `extract_rar` возвращал всё
    # содержимое каталога — чужой PDF мог быть принят за отчёт этой компании.
    tmp_dir = Path(tempfile.mkdtemp(dir=downloads_dir, prefix="_unpack_"))

    try:
        ext = archive_path.suffix.lower()
        if ext == ".zip":
            extracted_files = extract_zip(archive_path, tmp_dir)
        elif ext in (".rar", ".7z"):
            try:
                extracted_files = extract_rar(archive_path, tmp_dir)
            except RuntimeError as e:
                result["status"] = "skipped"
                result["error"] = str(e)
                log_lines.append(f"  [skip] {ext.upper()} не распакован: {e}")
                _write_log(log_file, log_lines)
                return result
        else:
            result["status"] = "error"
            result["error"] = f"Неизвестный формат: {ext}"
            log_lines.append(f"  ОШИБКА: неизвестный формат {ext}")
            _write_log(log_file, log_lines)
            return result

        log_lines.append(f"  Извлечено файлов: {len(extracted_files)}")

        # Фильтруем: только PDF, исключаем подписи
        sign_exts = {".p7s", ".sig", ".pkcs7", ".der", ".cer"}
        pdfs = [f for f in extracted_files if f.suffix.lower() == ".pdf"]
        signatures = [f for f in extracted_files if f.suffix.lower() in sign_exts]
        others = [f for f in extracted_files if f not in pdfs and f not in signatures]

        for sig in signatures:
            result["skipped"].append(sig.name)
            log_lines.append(f"  [skip] Подпись: {sig.name}")

        office = [f for f in others if f.suffix.lower() in OFFICE_EXTS]
        if not pdfs and office:
            converted = convert_office_to_pdf(office, tmp_dir)
            if converted:
                pdfs.extend(converted)
                log_lines.append(f"  конвертировано в PDF: {len(converted)} из {len(office)}")

        for other in others:
            if other.suffix.lower() in OFFICE_EXTS and pdfs:
                result["skipped"].append(other.name)
                log_lines.append(f"  [skip] исходник формы: {other.name}")
                continue
            result["skipped"].append(other.name)
            log_lines.append(f"  [skip] Не PDF: {other.name}")

        if not pdfs:
            if office:
                result["status"] = "needs_review"
                result["error"] = ("отчётность только в XLSX/XLS — конвертер PDF "
                                   "недоступен, архив оставлен для ручного разбора")
                log_lines.append("  [?] только офисные формы — PDF не создан")
                _append_needs_review(archive_path, meta, result["error"])
                _write_log(log_file, log_lines)
                return result
            result["status"] = "error"
            result["error"] = "PDF-файлы не найдены в архиве"
            log_lines.append("  ОШИБКА: PDF-файлы не найдены")
            _write_log(log_file, log_lines)
            return result

        # Выбор файла: не «самый крупный», а «самый похожий на отчётность».
        # Пояснения к отчётности крупнее самих форм, поэтому размер как критерий
        # систематически даёт неверный результат.
        analysis = pdf_pick.analyse(pdfs)
        picked, how = pdf_pick.plan(analysis)
        result["pick"] = how
        log_lines.append(f"  Состав: {pdf_pick.describe(analysis)}")

        if not picked:
            result["status"] = "needs_review"
            result["error"] = "в архиве только пояснения/приложения, отчётности нет"
            log_lines.append("  [?] только пояснения — файл не создан")
            _append_needs_review(archive_path, meta, result["error"])
            _write_log(log_file, log_lines)
            return result

        target_name = f"{meta['company']}_{meta['period']}_{meta['year']}.pdf"
        target_path = downloads_dir / target_name

        if target_path.exists():
            for i in range(2, 100):
                indexed_name = f"{meta['company']}_{meta['period']}_{meta['year']}_{i}.pdf"
                target_path = downloads_dir / indexed_name
                if not target_path.exists():
                    break

        if len(picked) == 1:
            shutil.copy2(picked[0].path, target_path)
            log_lines.append(f"  взято ({how}): {picked[0].path.name}")
        else:
            ok = pdf_pick.merge_pdfs([p.path for p in picked], target_path)
            if not ok:
                result["status"] = "error"
                result["error"] = "не удалось склеить формы в один PDF"
                log_lines.append("  ОШИБКА: склейка не удалась")
                _write_log(log_file, log_lines)
                return result
            log_lines.append(f"  склеено форм ({how}): " +
                             ", ".join(p.path.name for p in picked))

        result["extracted"].append(target_path.name)
        log_lines.append(f"  [OK] {target_path.name} ({target_path.stat().st_size / 1024:.0f} КБ)")

        # Запасное правило срабатывает, когда роль файла не опознана по имени.
        # Файл оставляем (правил названий у эмитентов нет, отчётность бывает
        # под любым именем), но случай фиксируем — иначе ошибку видно только
        # задним числом, как с «ПИ ООО ЛК Спектр» и «Перечнем инсайдерской
        # информации».
        if how == "fallback":
            reason = (f"взято по запасному правилу, роль файла не определена: "
                      f"«{picked[0].path.name}» — сверить, что это отчётность")
            _append_needs_review(archive_path, meta, reason)
            log_lines.append(f"  [!] {reason}")

        used = {p.path for p in picked}
        for pdf in pdfs:
            if pdf not in used:
                result["skipped"].append(pdf.name)
                role = next((r.role for r in analysis["roles"] if r.path == pdf), "?")
                log_lines.append(f"  [skip] {role}: {pdf.name}")

        if delete_archive:
            archive_path.unlink()
            log_lines.append(f"  [del] Архив удалён: {archive_path.name}")

    except (OSError, shutil.Error) as e:
        result["status"] = "error"
        result["error"] = str(e)
        log_lines.append(f"  ОШИБКА: {e}")

    finally:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)

    _write_log(log_file, log_lines)
    return result


def _write_log(log_file: Path | None, lines: list[str]) -> None:
    """Дописывает строки в лог-файл."""
    if log_file is None:
        return
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with open(log_file, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n\n")


def _clean_stale_tmp(downloads_dir: Path) -> int:
    """Убрать временные каталоги распаковки, оставшиеся от убитых прогонов."""
    stale = [d for d in downloads_dir.glob("_unpack_*") if d.is_dir()]
    legacy = downloads_dir / "_tmp_unpack"
    if legacy.is_dir():
        stale.append(legacy)
    for d in stale:
        shutil.rmtree(d, ignore_errors=True)
    return len(stale)


def unpack_all(
    downloads_dir: str = "downloads",
    delete_archive: bool = True,
    log_file: str = "logs/unpack.log",
) -> list[dict]:
    """Распаковывает все архивы в папке downloads/."""
    dl_dir = Path(downloads_dir)
    log_path = Path(log_file)

    if not dl_dir.exists():
        print(f"Папка {downloads_dir} не найдена")
        return []

    stale = _clean_stale_tmp(dl_dir)
    if stale:
        print(f"Удалено временных каталогов от прошлых прогонов: {stale}")

    archives = sorted(
        [a for a in dl_dir.glob("*.zip") if not a.name.startswith("_")]
        + [a for a in dl_dir.glob("*.rar") if not a.name.startswith("_")]
        + [a for a in dl_dir.glob("*.7z") if not a.name.startswith("_")]
    )

    if not archives:
        print("Архивы не найдены")
        return []

    print(f"Найдено архивов: {len(archives)}")

    results: list[dict] = []
    for archive in archives:
        print(f"\nРаспаковка: {archive.name}")
        result = unpack_archive(
            archive_path=archive,
            downloads_dir=dl_dir,
            delete_archive=delete_archive,
            log_file=log_path,
        )
        results.append(result)

        status = "[OK]" if result["status"] == "ok" else "[skip]" if result["status"] == "skipped" else "[!]"
        if result.get("pick") == "fallback":
            status = "[OK?]"
        extracted = ", ".join(result["extracted"]) if result["extracted"] else "нет"
        print(f"  {status} Извлечено: {extracted} | Отброшено: {len(result['skipped'])}")

    ok = sum(1 for r in results if r["status"] == "ok")
    errors = sum(1 for r in results if r["status"] == "error")
    skipped = sum(1 for r in results if r["status"] == "skipped")
    fallbacks = [r for r in results if r.get("pick") == "fallback"]
    print(f"\n{'=' * 40}")
    print(f"Распаковано: {ok}/{len(results)} | Ошибок: {errors} | Пропущено (RAR): {skipped}")
    if fallbacks:
        print(f"По запасному правилу (сверить глазами): {len(fallbacks)} — "
              f"записаны в {NEEDS_REVIEW}")
        for r in fallbacks:
            print(f"   ? {r['archive']}: {', '.join(r['extracted']) or '—'}")
    print(f"Лог: {log_file}")

    return results


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Распаковка архивов e-disclosure")
    parser.add_argument("--dir", default="downloads", help="Папка с архивами")
    parser.add_argument("--keep-archive", action="store_true", help="Не удалять архивы")
    args = parser.parse_args()

    unpack_all(
        downloads_dir=args.dir,
        delete_archive=not args.keep_archive,
    )
