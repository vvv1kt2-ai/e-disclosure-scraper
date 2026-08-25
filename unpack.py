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

import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from datetime import datetime

# Путь к 7-Zip (ищем автоматически)
SEVEN_ZIP_PATHS = [
    r"C:\Program Files\7-Zip\7z.exe",
    r"C:\Program Files (x86)\7-Zip\7z.exe",
]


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


def pick_largest_pdf(files: list[Path]) -> Path | None:
    """Выбирает самый большой PDF-файл из списка."""
    pdfs = [f for f in files if f.suffix.lower() == ".pdf"]
    if not pdfs:
        return None
    return max(pdfs, key=lambda f: f.stat().st_size)


def extract_zip(archive_path: Path, dest: Path) -> list[Path]:
    """Распаковывает zip-архив."""
    extracted = []
    with zipfile.ZipFile(archive_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            target = dest / info.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                dst.write(src.read())
            extracted.append(target)
    return extracted


def extract_rar(archive_path: Path, dest: Path) -> list[Path]:
    """Распаковывает rar-архив через 7-Zip."""
    seven_zip = _find_7zip()
    if not seven_zip:
        raise RuntimeError(
            "7-Zip не найден. Установите 7-Zip: https://7-zip.org/"
        )

    result = subprocess.run(
        [seven_zip, "x", str(archive_path), f"-o{dest}", "-y"],
        capture_output=True,
        text=True,
        timeout=120,
    )

    if result.returncode != 0:
        raise RuntimeError(f"7-Zip ошибка: {result.stderr.strip() or result.stdout.strip()}")

    return [f for f in dest.rglob("*") if f.is_file()]


def unpack_archive(
    archive_path: Path,
    downloads_dir: Path,
    pick_strategy: str = "largest",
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

    tmp_dir = downloads_dir / "_tmp_unpack"
    tmp_dir.mkdir(exist_ok=True)

    try:
        ext = archive_path.suffix.lower()
        if ext == ".zip":
            extracted_files = extract_zip(archive_path, tmp_dir)
        elif ext == ".rar":
            try:
                extracted_files = extract_rar(archive_path, tmp_dir)
            except RuntimeError as e:
                result["status"] = "skipped"
                result["error"] = str(e)
                log_lines.append(f"  [skip] RAR не распакован: {e}")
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

        for other in others:
            result["skipped"].append(other.name)
            log_lines.append(f"  [skip] Не PDF: {other.name}")

        if not pdfs:
            result["status"] = "error"
            result["error"] = "PDF-файлы не найдены в архиве"
            log_lines.append("  ОШИБКА: PDF-файлы не найдены")
            _write_log(log_file, log_lines)
            return result

        chosen = pick_largest_pdf(pdfs) if pick_strategy == "largest" else (pdfs[0] if pdfs else None)
        if not chosen:
            result["status"] = "error"
            result["error"] = "Не удалось выбрать PDF"
            log_lines.append("  ОШИБКА: не удалось выбрать PDF")
            _write_log(log_file, log_lines)
            return result

        # Переименовываем и перемещаем
        target_name = f"{meta['company']}_{meta['period']}_{meta['year']}.pdf"
        target_path = downloads_dir / target_name

        if target_path.exists():
            for i in range(2, 100):
                indexed_name = f"{meta['company']}_{meta['period']}_{meta['year']}_{i}.pdf"
                target_path = downloads_dir / indexed_name
                if not target_path.exists():
                    break

        shutil.copy2(chosen, target_path)
        result["extracted"].append(target_name)
        log_lines.append(f"  [OK] {target_name} ({target_path.stat().st_size / 1024:.0f} КБ)")

        for pdf in pdfs:
            if pdf != chosen:
                result["skipped"].append(pdf.name)
                log_lines.append(f"  [skip] PDF (не выбран): {pdf.name}")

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


def unpack_all(
    downloads_dir: str = "downloads",
    pick_strategy: str = "largest",
    delete_archive: bool = True,
    log_file: str = "logs/unpack.log",
) -> list[dict]:
    """Распаковывает все архивы в папке downloads/."""
    dl_dir = Path(downloads_dir)
    log_path = Path(log_file)

    if not dl_dir.exists():
        print(f"Папка {downloads_dir} не найдена")
        return []

    archives = sorted(
        [a for a in dl_dir.glob("*.zip") if not a.name.startswith("_")]
        + [a for a in dl_dir.glob("*.rar") if not a.name.startswith("_")]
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
            pick_strategy=pick_strategy,
            delete_archive=delete_archive,
            log_file=log_path,
        )
        results.append(result)

        status = "[OK]" if result["status"] == "ok" else "[skip]" if result["status"] == "skipped" else "[!]"
        extracted = ", ".join(result["extracted"]) if result["extracted"] else "нет"
        print(f"  {status} Извлечено: {extracted} | Отброшено: {len(result['skipped'])}")

    ok = sum(1 for r in results if r["status"] == "ok")
    errors = sum(1 for r in results if r["status"] == "error")
    skipped = sum(1 for r in results if r["status"] == "skipped")
    print(f"\n{'=' * 40}")
    print(f"Распаковано: {ok}/{len(results)} | Ошибок: {errors} | Пропущено (RAR): {skipped}")
    print(f"Лог: {log_file}")

    return results


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Распаковка архивов e-disclosure")
    parser.add_argument("--dir", default="downloads", help="Папка с архивами")
    parser.add_argument("--keep-archive", action="store_true", help="Не удалять архивы")
    parser.add_argument("--strategy", default="largest", choices=["largest", "first"],
                        help="Стратегия выбора PDF")
    args = parser.parse_args()

    unpack_all(
        downloads_dir=args.dir,
        pick_strategy=args.strategy,
        delete_archive=not args.keep_archive,
    )
