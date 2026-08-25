"""
e-disclosure.ru Scraper — двухфазное скачивание отчётности.

Фаза 1: Проверка — парсим таблицу, ищем нужный отчёт (период + год)
Фаза 2: Скачивание — скачиваем целевой + прошлогодний, распаковываем
"""

import csv
import json
import os
import random
import re
import time
from pathlib import Path
from urllib.parse import urlparse

import yaml
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright


# Период → ключевые слова для поиска в тексте
PERIOD_KEYWORDS = {
    3: ["3 мес", "3 меж", "3 кв"],
    6: ["6 мес", "6 меж", "полугод"],
    9: ["9 мес", "9 меж"],
    12: ["12 мес", "годов", "за год"],
}


class DisclosureScraper:
    """Основной класс скрапера для e-disclosure.ru."""

    def __init__(self, config_path: str = "config.yaml"):
        with open(config_path, "r", encoding="utf-8") as f:
            self.config = yaml.safe_load(f)
        self.paths = self.config["paths"]
        self.delays = self.config["delays"]
        self.state = self._load_state()
        self.downloads_dir = Path(self.paths["downloads_dir"])
        self.downloads_dir.mkdir(exist_ok=True)

    # ── State ────────────────────────────────────────────────────────

    def _load_state(self) -> dict:
        state_path = self.paths["state_file"]
        if os.path.exists(state_path):
            with open(state_path, "r", encoding="utf-8") as f:
                return json.load(f)
        return {"downloaded": {}, "last_run": None}

    def _save_state(self):
        with open(self.paths["state_file"], "w", encoding="utf-8") as f:
            json.dump(self.state, f, ensure_ascii=False, indent=2)

    # ── URLs ─────────────────────────────────────────────────────────

    def load_urls(self) -> list[dict]:
        urls = []
        with open(self.paths["urls_file"], "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                url = row.get("url", "").strip()
                name = row.get("name", "").strip()
                if url and "files.aspx" in url and "type=3" in url:
                    urls.append({"url": url, "name": name})
        print(f"Загружено {len(urls)} URL")
        return urls

    def load_urls_missing_only(self, period: int, year: int) -> list[dict]:
        """Загружает только компании из missing.csv для повторной проверки."""
        missing_file = self.paths.get("missing_file", "missing.csv")
        if not os.path.exists(missing_file):
            print(f"Файл {missing_file} не найден")
            return []

        all_urls = self.load_urls()
        all_names = {u["name"]: u for u in all_urls}

        missing_names = set()
        with open(missing_file, "r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if row.get("период") == str(period) and row.get("год") == str(year):
                    missing_names.add(row.get("компания", "").strip())

        urls = [all_names[n] for n in missing_names if n in all_names]
        print(f"Повторная проверка: {len(urls)} компаний (были без {period}мес {year})")
        return urls

    # ── Browser ──────────────────────────────────────────────────────

    def _create_browser(self, playwright):
        browser = playwright.chromium.launch(
            headless=self.config["browser"]["headless"],
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(
            user_agent=self.config["browser"]["user_agent"],
            viewport=self.config["browser"]["viewport"],
            locale=self.config["browser"]["locale"],
            timezone_id=self.config["browser"]["timezone_id"],
        )
        page = context.new_page()
        page.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
        """)
        return browser, context, page

    # ── Captcha ──────────────────────────────────────────────────────

    def _has_captcha(self, page) -> bool:
        url = page.url
        keywords = self.config["site"]["captcha_keywords"]
        return any(kw in url.lower() for kw in keywords)

    def _page_has_content(self, page) -> bool:
        try:
            return page.query_selector("table") is not None
        except Exception:
            return False

    def _wait_for_captcha(self, page) -> bool:
        if not self._has_captcha(page):
            return True

        print("\n" + "=" * 60)
        print("[!] ОБНАРУЖЕНА КАПЧА!")
        print("Решите её вручную в окне браузера.")
        print(f"Таймаут: {self.config['parsing']['timeouts']['captcha_wait'] // 1000} сек")
        print("=" * 60)

        timeout = self.config["parsing"]["timeouts"]["captcha_wait"] / 1000
        start = time.time()
        last_url = ""
        prev_content = ""

        while time.time() - start < timeout:
            time.sleep(2)
            current_url = page.url

            if current_url != last_url:
                remaining = int(timeout - (time.time() - start))
                print(f"  URL: {current_url[:80]}...  (осталось {remaining}с)")
                last_url = current_url

            if not self._has_captcha(page):
                print("[OK] Капча решена!")
                time.sleep(self.delays["after_captcha"])
                try:
                    page.wait_for_load_state(
                        "networkidle",
                        timeout=self.config["parsing"]["timeouts"]["network_idle"],
                    )
                except Exception:
                    pass
                return True

            if self._page_has_content(page):
                print("[OK] Капча решена (таблица обнаружена)!")
                time.sleep(self.delays["after_captcha"])
                return True

            try:
                current_text = page.inner_text("body")
                if prev_content and current_text != prev_content:
                    if len(current_text) > len(prev_content) * 1.5:
                        print("[OK] Капча решена (контент изменился)!")
                        time.sleep(self.delays["after_captcha"])
                        return True
                prev_content = current_text
            except Exception:
                pass

        print("[!] Таймаут ожидания капчи")
        return False

    # ── Parsing ──────────────────────────────────────────────────────

    def _parse_table(self, html: str) -> list[dict]:
        soup = BeautifulSoup(html, "html.parser")
        tables = soup.find_all("table")

        target_table = None
        for table in tables:
            headers = [th.get_text(strip=True) for th in table.find_all("th")]
            joined = " ".join(headers)
            if any(kw in joined for kw in ["№", "Тип", "Отчетный", "Файл"]):
                target_table = table
                break

        if not target_table:
            for table in tables:
                if len(table.find_all("tr")) > 2:
                    target_table = table
                    break

        if not target_table:
            return []

        headers = [th.get_text(strip=True) for th in target_table.find_all("th")]
        headers = [h for h in headers if h]

        data = []
        for row in target_table.find_all("tr")[1:]:
            cells = row.find_all("td")
            if not cells:
                continue
            row_data = {}
            for i, cell in enumerate(cells):
                if i >= len(headers):
                    break
                text = cell.get_text(strip=True)
                row_data[headers[i]] = text
                link = cell.find("a")
                if link and link.get("href"):
                    href = link["href"]
                    if href.startswith("/"):
                        href = f"https://e-disclosure.ru{href}"
                    row_data[f"{headers[i]}_ссылка"] = href
            if any(row_data.values()):
                data.append(row_data)
        return data

    # ── Period matching ──────────────────────────────────────────────

    def _row_matches_period(self, row: dict, period: int, year: int) -> bool:
        """Проверяет, соответствует ли строка таблицы нужному периоду и году."""
        # Находим текст периода
        period_text = ""
        for key, value in row.items():
            if "отчетн" in key.lower() or "период" in key.lower():
                period_text = value.lower()
                break

        if not period_text:
            return False

        # Проверяем год
        year_match = re.search(r"\b(20\d{2})\b", period_text)
        if not year_match or int(year_match.group(1)) != year:
            return False

        # Проверяем период
        if period == 12:
            # Годовой: просто год ("2025") или "годов"
            if re.match(r"^\d{4}$", period_text.strip()):
                return True
            return any(kw in period_text for kw in PERIOD_KEYWORDS[12])
        else:
            # Квартальные: "3 месяца", "6 месяцев", "9 месяцев"
            return any(kw in period_text for kw in PERIOD_KEYWORDS.get(period, []))

    def _get_period_short(self, period: int) -> str:
        """Число → короткое обозначение для имени файла."""
        mapping = {3: "3мес", 6: "6мес", 9: "9мес", 12: "год"}
        return mapping.get(period, f"{period}мес")

    # ── File operations ──────────────────────────────────────────────

    def _sanitize_filename(self, name: str) -> str:
        name = re.sub(r'[\\/*?:"<>|]', "", name)
        name = re.sub(r"\s+", " ", name).strip()
        return name[: self.config["download"]["max_filename_length"]]

    def _extract_file_info(self, row_data: dict) -> tuple[str, str]:
        file_url = None
        for key, value in row_data.items():
            if "ссылка" in key.lower() and "fileload" in str(value).lower():
                file_url = value
                break
        if not file_url:
            for key, value in row_data.items():
                if "ссылка" in key.lower() and isinstance(value, str) and value.startswith("http"):
                    file_url = value
                    break

        ext = None
        for key, value in row_data.items():
            if key.lower() == "файл" and isinstance(value, str):
                ext_candidate = value.split(",")[0].strip().lower()
                if ext_candidate in ("zip", "rar", "7z", "pdf", "xls", "xlsx", "doc", "docx"):
                    ext = ext_candidate
                    break

        if not ext and file_url:
            parsed = urlparse(file_url)
            path_ext = Path(parsed.path).suffix.lower()
            if path_ext:
                ext = path_ext.lstrip(".")

        if not ext:
            ext = "zip"

        return file_url, ext

    def _make_filename(self, company: str, period: int, year: int, ext: str) -> str:
        """Генерирует имя файла: Компания_6мес_2026.zip"""
        safe = self._sanitize_filename(company)
        period_short = self._get_period_short(period)
        return f"{safe}_{period_short}_{year}.{ext}"

    def _download_file(self, page, file_url: str, filepath: Path) -> bool:
        if not file_url:
            return False

        retries = self.config["download"].get("retries", 3)
        backoff = self.config["download"].get("retry_backoff", 2.0)
        timeout_ms = self.config["download"]["timeout"] * 1000

        for attempt in range(retries):
            try:
                response = page.request.get(file_url, timeout=timeout_ms)
                if response.ok:
                    filepath.parent.mkdir(parents=True, exist_ok=True)
                    with open(filepath, "wb") as f:
                        f.write(response.body())
                    size_kb = filepath.stat().st_size / 1024
                    print(f"  [>] Скачан: {filepath.name} ({size_kb:.0f} КБ)")
                    return True
                else:
                    print(f"  [!] HTTP {response.status}")
            except Exception as e:
                print(f"  [!] Попытка {attempt + 1}/{retries}: {e}")

            if attempt < retries - 1:
                wait = backoff ** attempt
                time.sleep(wait)

        print(f"  [!] Не удалось скачать")
        return False

    # ── Navigate to page ─────────────────────────────────────────────

    def _navigate_to_page(self, page, url: str) -> bool:
        """Переходит на страницу, обрабатывает капчу. Возвращает True если страница загружена."""
        try:
            page.goto(url, timeout=self.config["parsing"]["timeouts"]["goto"], wait_until="commit")
        except Exception as e:
            print(f"  [!] Ошибка перехода: {e}")
            return False

        if not self._wait_for_captcha(page):
            return False

        time.sleep(self.config["parsing"]["page_load_delay"])

        for attempt in range(5):
            try:
                page.wait_for_selector("table", timeout=self.config["parsing"]["timeouts"]["table_load"])
                return True
            except Exception:
                time.sleep(attempt + 1)
                if self._has_captcha(page) and not self._wait_for_captcha(page):
                    return False
        return False

    def _get_table_data(self, page) -> list[dict]:
        """Прокручивает страницу и извлекает данные таблицы."""
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        time.sleep(self.config["parsing"]["scroll_pause"])
        page.evaluate("window.scrollTo(0, 0)")
        time.sleep(1)
        html = page.content()
        return self._parse_table(html)

    # ── Phase 1: Check ───────────────────────────────────────────────

    def check_company(self, page, url_data: dict, period: int, year: int) -> dict:
        """
        Фаза 1: Проверяет, есть ли у компании нужный отчёт.

        Возвращает:
          {"found": bool, "row": dict|None, "url": str, "name": str}
        """
        name = url_data["name"]
        url = url_data["url"]
        result = {"found": False, "row": None, "url": url, "name": name}

        if not self._navigate_to_page(page, url):
            return result

        data = self._get_table_data(page)
        period_short = self._get_period_short(period)

        for row in data:
            if self._row_matches_period(row, period, year):
                result["found"] = True
                result["row"] = row
                file_url, ext = self._extract_file_info(row)
                result["filename"] = self._make_filename(name, period, year, ext)
                result["file_url"] = file_url
                print(f"  [+] Найден: {result['filename']}")
                return result

        print(f"  [-] Нет отчёта за {period_short} {year}")
        return result

    # ── Phase 2: Download ────────────────────────────────────────────

    def download_report(
        self, page, url_data: dict, period: int, year: int
    ) -> bool:
        """
        Фаза 2: Скачивает отчёт за указанный период.
        Переходит на страницу, ищет нужный отчёт, скачивает.
        """
        name = url_data["name"]
        period_short = self._get_period_short(period)

        if not self._navigate_to_page(page, url_data["url"]):
            return False

        data = self._get_table_data(page)

        for row in data:
            if self._row_matches_period(row, period, year):
                file_url, ext = self._extract_file_info(row)
                filename = self._make_filename(name, period, year, ext)
                filepath = self.downloads_dir / filename

                # Проверяем state
                row_key = f"{name}_{filename}"
                if row_key in self.state.get("downloaded", {}):
                    print(f"  [skip] Уже скачан: {filename}")
                    return True

                if self._download_file(page, file_url, filepath):
                    self.state.setdefault("downloaded", {})[row_key] = {
                        "url": url_data["url"],
                        "filename": filename,
                        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                    }
                    self._save_state()
                    return True
                return False

        print(f"  [-] Отчёт за {period_short} {year} не найден при скачивании")
        return False

    # ── Missing ──────────────────────────────────────────────────────

    def _save_missing(self, missing: list[dict], period: int, year: int):
        """Сохраняет список компаний без нужного отчёта в missing.csv."""
        missing_file = self.paths.get("missing_file", "missing.csv")
        target = missing_file

        rows = []
        for m in missing:
            rows.append({
                "компания": m["name"],
                "url": m["url"],
                "период": period,
                "год": year,
                "причина": m.get("reason", "нет отчёта"),
            })

        fieldnames = ["компания", "url", "период", "год", "причина"]

        try:
            with open(target, "w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)
        except PermissionError:
            import datetime
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            base, ext = os.path.splitext(target)
            target = f"{base}_{ts}{ext}"
            with open(target, "w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)

        print(f"Сохранено в {target}: {len(rows)} компаний")

    # ── Main run ─────────────────────────────────────────────────────

    def run(
        self,
        period: int,
        year: int,
        urls: list[dict] | None = None,
        missing_only: bool = False,
    ):
        """
        Основной запуск: двухфазное скачивание.

        Фаза 1: Проверяем всех → кто нашёл нужный отчёт
        Фаза 2: Скачиваем нужный + прошлый год
        """
        if urls is None:
            if missing_only:
                urls = self.load_urls_missing_only(period, year)
            else:
                urls = self.load_urls()

        if not urls:
            print("Нет URL для обработки")
            return

        total = len(urls)
        period_short = self._get_period_short(period)
        prev_year = year - 1

        print(f"\n{'=' * 60}")
        print(f"[ДВУХФАЗНОЕ СКАЧИВАНИЕ]")
        print(f"   Целевой период: {period_short} {year}")
        print(f"   Прошлый год: {period_short} {prev_year}")
        print(f"   Компаний: {total}")
        print(f"{'=' * 60}")

        found_companies = []
        missing_companies = []

        with sync_playwright() as pw:
            browser, context, page = self._create_browser(pw)

            # ═══ Фаза 1: Проверка ═══
            print(f"\n{'─' * 60}")
            print(f"[ФАЗА 1] Проверка наличия отчётов за {period_short} {year}")
            print(f"{'─' * 60}")

            for i, url_data in enumerate(urls):
                num = i + 1
                if i > 0:
                    delay = random.uniform(self.delays["min"], self.delays["max"])
                    time.sleep(delay)

                print(f"\n[{num}/{total}] {url_data['name']}")
                result = self.check_company(page, url_data, period, year)

                if result["found"]:
                    found_companies.append(result)
                else:
                    missing_companies.append(url_data)

            # Сохраняем missing
            if missing_companies:
                self._save_missing(missing_companies, period, year)

            print(f"\n{'─' * 60}")
            print(f"[ИТОГ ФАЗЫ 1]")
            print(f"   Найдено: {len(found_companies)} / {total}")
            print(f"   Пропущено: {len(missing_companies)}")
            print(f"{'─' * 60}")

            if not found_companies:
                print("\nНет компаний с нужным отчётом. Скачивание не требуется.")
                browser.close()
                return

            # ═══ Фаза 2: Скачивание ═══
            print(f"\n{'─' * 60}")
            print(f"[ФАЗА 2] Скачивание отчётов")
            print(f"{'─' * 60}")

            downloaded_count = 0
            for i, company in enumerate(found_companies):
                num = i + 1
                if i > 0:
                    delay = random.uniform(self.delays["min"], self.delays["max"])
                    time.sleep(delay)

                name = company["name"]
                print(f"\n[{num}/{len(found_companies)}] {name}")

                # Скачиваем текущий период
                print(f"  -> {period_short} {year}")
                url_data = {"url": company["url"], "name": name}
                if self.download_report(page, url_data, period, year):
                    downloaded_count += 1

                # Скачиваем прошлый год
                print(f"  -> {period_short} {prev_year}")
                self.download_report(page, url_data, period, prev_year)

            browser.close()

        # Сохраняем результаты
        self.state["last_run"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self._save_state()

        print(f"\n{'=' * 60}")
        print(f"[ГОТОВО]")
        print(f"   Проверено: {total}")
        print(f"   Найдено: {len(found_companies)}")
        print(f"   Скачано: {downloaded_count}")
        print(f"   Пропущено: {len(missing_companies)}")
        print(f"   Файлы: {self.paths['downloads_dir']}/")
        print(f"{'=' * 60}")

    # ── Legacy run (без фильтрации по периоду) ──────────────────────

    def run_all(self, urls: list[dict] | None = None, download_files: bool = True):
        """Скачивает все отчёты со всех страниц (старая логика)."""
        if urls is None:
            urls = self.load_urls()
        total = len(urls)
        print(f"\n[ЗАПУСК] Компаний: {total}, Скачивание: {'да' if download_files else 'нет'}")

        with sync_playwright() as pw:
            browser, context, page = self._create_browser(pw)

            for i, url_data in enumerate(urls):
                if i > 0:
                    time.sleep(random.uniform(self.delays["min"], self.delays["max"]))

                print(f"\n[{i+1}/{total}] {url_data['name']}")
                if not self._navigate_to_page(page, url_data["url"]):
                    continue

                data = self._get_table_data(page)
                if download_files:
                    for row in data:
                        file_url, ext = self._extract_file_info(row)
                        # Генерируем имя по-старому (нужен period из данных)
                        period_text = ""
                        for key, value in row.items():
                            if "отчетн" in key.lower() or "период" in key.lower():
                                period_text = value
                                break
                        filename = self._sanitize_filename(url_data["name"]) + "_" + re.sub(r'[^\w]', '_', period_text)[:30] + f".{ext}"
                        filepath = self.downloads_dir / filename
                        self._download_file(page, file_url, filepath)

            browser.close()

    # ── Unpack ───────────────────────────────────────────────────────

    def unpack_downloads(self):
        """Распаковывает все архивы в downloads/."""
        from unpack import unpack_all

        unpack_cfg = self.config.get("unpack", {})
        unpack_all(
            downloads_dir=self.paths["downloads_dir"],
            pick_strategy=unpack_cfg.get("pick_strategy", "largest"),
            delete_archive=unpack_cfg.get("delete_archive", True),
            delete_others=unpack_cfg.get("delete_others", True),
            log_file=self.paths.get("unpack_log", "logs/unpack.log"),
        )
