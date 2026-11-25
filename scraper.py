"""
e-disclosure.ru Scraper — двухфазное скачивание отчётности.

Фаза 1: Проверка — парсим таблицу, ищем нужный отчёт (период + год)
Фаза 2: Скачивание — скачиваем целевой + прошлогодний, распаковываем
"""

import csv
import datetime
import json
import os
import random
import re
import time
from pathlib import Path
from urllib.parse import urlparse

import yaml
from bs4 import BeautifulSoup
from playwright.sync_api import Page, Playwright, sync_playwright
from playwright.sync_api import Error as PWError


# Период → ключевые слова для поиска в тексте
PERIOD_KEYWORDS: dict[int, list[str]] = {
    3: ["3 мес", "3 меж", "3 кв"],
    6: ["6 мес", "6 меж", "полугод"],
    9: ["9 мес", "9 меж"],
    12: ["12 мес", "годов", "за год"],
}

PERIOD_SHORT: dict[int, str] = {3: "3мес", 6: "6мес", 9: "9мес", 12: "год"}

# Общая сессия с e-disclosure: те же cookies, что использует поиск карточек.
# Без неё antibot (ServicePipe) срабатывает заново на каждой странице.
STATE_FILE = Path("data/edisclosure_state.json")
PROFILE_DIR = Path("data/chrome_profile")   # постоянный профиль Chrome


class DisclosureScraper:
    """Основной класс скрапера для e-disclosure.ru."""

    def __init__(self, config_path: str = "config.yaml"):
        with open(config_path, "r", encoding="utf-8") as f:
            self.config = yaml.safe_load(f)
        self.paths: dict = self.config["paths"]
        self.delays: dict = self.config["delays"]
        self.state: dict = self._load_state()
        self.downloads_dir = Path(self.paths["downloads_dir"])
        self.downloads_dir.mkdir(exist_ok=True)

    # ── Config helpers ───────────────────────────────────────────────

    def _cfg(self, *keys: str, default=None):
        """Получает значение из вложенного конфига по цепочке ключей."""
        obj = self.config
        for key in keys:
            if isinstance(obj, dict):
                obj = obj.get(key, default)
            else:
                return default
        return obj

    # ── State ────────────────────────────────────────────────────────

    def _load_state(self) -> dict:
        """Читает состояние; битый файл откладывает в сторону, а не роняет запуск.

        `state.json` — кэш: истина о скачанном лежит на диске, поэтому потеря
        состояния не приводит к повторной закачке (`download_report` проверяет
        ещё и наличие файла).
        """
        state_path = Path(self.paths["state_file"])
        if not state_path.exists():
            return {"downloaded": {}, "last_run": None}

        try:
            with open(state_path, "r", encoding="utf-8") as f:
                state = json.load(f)
        except (json.JSONDecodeError, OSError) as exc:
            broken = state_path.with_name(
                f"{state_path.stem}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}"
                f"{state_path.suffix}")
            try:
                os.replace(state_path, broken)
                print(f"! {state_path} повреждён ({exc}) — отложен в {broken.name}. "
                      f"Состояние начинается заново; скачанное на диске не качается повторно")
            except OSError:
                print(f"! {state_path} повреждён ({exc}) и не удалось его отложить — "
                      f"состояние начинается заново")
            return {"downloaded": {}, "last_run": None}

        if not isinstance(state, dict):
            print(f"! {state_path}: ожидался объект, получен {type(state).__name__} — "
                  f"состояние начинается заново")
            return {"downloaded": {}, "last_run": None}
        if not isinstance(state.get("downloaded", {}), dict):
            print(f"! {state_path}: поле downloaded не словарь — сброшено")
            state["downloaded"] = {}
        state.setdefault("downloaded", {})
        state.setdefault("last_run", None)
        return state

    def _save_state(self) -> None:
        """Пишет состояние атомарно: временный файл + os.replace.

        Прямая запись поверх (`open(..., "w")`) обрезает файл до записи, и
        прерывание в этот момент оставляет нечитаемый JSON — после чего падает
        каждый следующий запуск.
        """
        state_path = Path(self.paths["state_file"])
        tmp_path = state_path.with_name(state_path.name + ".tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(self.state, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, state_path)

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

        missing_names: set[str] = set()
        with open(missing_file, "r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if row.get("период") == str(period) and row.get("год") == str(year):
                    missing_names.add(row.get("компания", "").strip())

        urls = [all_names[n] for n in missing_names if n in all_names]
        print(f"Повторная проверка: {len(urls)} компаний (были без {period}мес {year})")
        return urls

    def _select_urls(self, period: int, year: int, missing_only: bool = False,
                     limit: int | None = None) -> list[dict]:
        """Список компаний для прогона: сначала источник, потом ограничение.

        `--limit` режет уже выбранный список, поэтому вместе с `--missing-only`
        ограничение применяется к пропущенным, а не ко всей таблице. Раньше
        `main.py` при `--limit` сам подставлял полный список, и `--missing-only`
        молча игнорировался.
        """
        urls = (self.load_urls_missing_only(period, year) if missing_only
                else self.load_urls())
        return urls[:limit] if limit else urls

    # ── Browser ──────────────────────────────────────────────────────

    def _create_browser(self, pw: Playwright) -> tuple:
        """Постоянный профиль Chrome.

        Обычный `launch()` даёт «чистый» браузер, и ServicePipe отдаёт
        antibot-челлендж на каждой странице — по 4 минуты на компанию.
        Постоянный профиль хранит cookies и отпечаток браузера: челлендж
        проходится один раз за ~20 секунд и больше не появляется.
        """
        profile = PROFILE_DIR
        profile.mkdir(parents=True, exist_ok=True)

        kwargs: dict = dict(
            user_data_dir=str(profile),
            headless=self._cfg("browser", "headless", default=False),
            args=["--disable-blink-features=AutomationControlled"],
            locale=self._cfg("browser", "locale"),
            timezone_id=self._cfg("browser", "timezone_id"),
            viewport=self._cfg("browser", "viewport"),
        )

        context = None
        for channel in ("chrome", None):
            try:
                context = pw.chromium.launch_persistent_context(
                    channel=channel, **kwargs
                )
                break
            except PWError:
                continue
        if context is None:
            raise RuntimeError(
                "не удалось запустить Chrome. Установите Google Chrome "
                "или выполните: python -m playwright install chromium")

        context.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        self._context = context
        page = context.pages[0] if context.pages else context.new_page()

        # контекст закрывается тем же вызовом, что и браузер
        return context, context, page

    def _save_browser_state(self) -> None:
        """Сохранить cookies, чтобы следующий запуск не проходил antibot заново."""
        ctx = getattr(self, "_context", None)
        if ctx is None:
            return
        try:
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            ctx.storage_state(path=str(STATE_FILE))
        except (PWError, OSError):
            pass

    # ── Captcha ──────────────────────────────────────────────────────

    def _has_captcha(self, page: Page) -> bool:
        keywords: list[str] = self._cfg("site", "captcha_keywords", default=[])
        return any(kw in page.url.lower() for kw in keywords)

    def _page_has_content(self, page: Page) -> bool:
        try:
            return page.query_selector("table") is not None
        except (PWError, TimeoutError, OSError):
            return False

    def _wait_for_captcha(self, page: Page) -> bool:
        if not self._has_captcha(page):
            return True

        captcha_timeout = self._cfg("parsing", "timeouts", "captcha_wait", default=120)
        after_captcha = self.delays.get("after_captcha", 5)

        print("\n" + "=" * 60)
        print("[!] ОБНАРУЖЕНА КАПЧА!")
        print("Решите её вручную в окне браузера.")
        print(f"Таймаут: {captcha_timeout:.0f} сек")
        print("=" * 60)

        start = time.time()
        last_url = ""
        prev_content = ""

        while time.time() - start < captcha_timeout:
            time.sleep(2)
            current_url = page.url

            if current_url != last_url:
                remaining = int(captcha_timeout - (time.time() - start))
                print(f"  URL: {current_url[:80]}...  (осталось {remaining}с)")
                last_url = current_url

            if not self._has_captcha(page):
                print("[OK] Капча решена!")
                time.sleep(after_captcha)
                self._wait_network_idle(page)
                return True

            if self._page_has_content(page):
                print("[OK] Капча решена (таблица обнаружена)!")
                time.sleep(after_captcha)
                return True

            try:
                current_text = page.inner_text("body")
                if prev_content and current_text != prev_content:
                    if len(current_text) > len(prev_content) * 1.5:
                        print("[OK] Капча решена (контент изменился)!")
                        time.sleep(after_captcha)
                        return True
                prev_content = current_text
            except (PWError, TimeoutError, OSError):
                pass

        print("[!] Таймаут ожидания капчи")
        return False

    def _wait_network_idle(self, page: Page) -> None:
        try:
            page.wait_for_load_state(
                "networkidle",
                timeout=self._cfg("parsing", "timeouts", "network_idle", default=30) * 1000,
            )
        except (PWError, TimeoutError, OSError):
            pass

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

        headers = [h for h in (th.get_text(strip=True) for th in target_table.find_all("th")) if h]

        data = []
        for row in target_table.find_all("tr")[1:]:
            cells = row.find_all("td")
            if not cells:
                continue
            row_data = {}
            for i, cell in enumerate(cells):
                if i >= len(headers):
                    break
                row_data[headers[i]] = cell.get_text(strip=True)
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

    def _get_period_text(self, row: dict) -> str:
        """Извлекает текст периода из строки таблицы."""
        for key, value in row.items():
            if "отчетн" in key.lower() or "период" in key.lower():
                return value.lower()
        return ""

    def _row_matches_period(self, row: dict, period: int, year: int) -> bool:
        """Проверяет, соответствует ли строка таблицы нужному периоду и году."""
        period_text = self._get_period_text(row)
        if not period_text:
            return False

        year_match = re.search(r"\b(20\d{2})\b", period_text)
        if not year_match or int(year_match.group(1)) != year:
            return False

        if period == 12:
            if re.match(r"^\d{4}$", period_text.strip()):
                return True
            return any(kw in period_text for kw in PERIOD_KEYWORDS[12])
        else:
            return any(kw in period_text for kw in PERIOD_KEYWORDS.get(period, []))

    @staticmethod
    def _get_period_short(period: int) -> str:
        """Число → короткое обозначение для имени файла."""
        return PERIOD_SHORT.get(period, f"{period}мес")

    # ── File operations ──────────────────────────────────────────────

    def _sanitize_filename(self, name: str) -> str:
        name = re.sub(r'[\\/*?:"<>|]', "", name)
        name = re.sub(r"\s+", " ", name).strip()
        return name[: self._cfg("download", "max_filename_length", default=200)]

    def _extract_file_info(self, row_data: dict) -> tuple[str | None, str]:
        """Извлекает URL файла и расширение из строки таблицы."""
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

        return file_url, ext or "zip"

    def _make_filename(self, company: str, period: int, year: int, ext: str) -> str:
        """Генерирует имя файла: Компания_6мес_2026.zip"""
        safe = self._sanitize_filename(company)
        period_short = self._get_period_short(period)
        return f"{safe}_{period_short}_{year}.{ext}"

    def _make_filename_from_period_text(self, company: str, period_text: str, ext: str) -> str:
        """Генерирует имя файла из текста периода (для legacy режима)."""
        safe = self._sanitize_filename(company)
        clean_period = re.sub(r'[^\w]', '_', period_text)[:30]
        return f"{safe}_{clean_period}.{ext}"

    def _download_file(self, page: Page, file_url: str, filepath: Path) -> bool:
        if not file_url:
            return False

        retries = self._cfg("download", "retries", default=3)
        backoff = self._cfg("download", "retry_backoff", default=2.0)
        timeout_ms = self._cfg("download", "timeout", default=60.0) * 1000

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
                print(f"  [!] HTTP {response.status}")
            except (PWError, TimeoutError, OSError) as e:
                print(f"  [!] Попытка {attempt + 1}/{retries}: {e}")

            if attempt < retries - 1:
                time.sleep(backoff ** attempt)

        print("  [!] Не удалось скачать")
        return False

    # ── Shared pipeline ──────────────────────────────────────────────

    def _navigate_to_page(self, page: Page, url: str) -> bool:
        """Переходит на страницу, обрабатывает капчу."""
        try:
            page.goto(
                url,
                timeout=self._cfg("parsing", "timeouts", "goto", default=90) * 1000,
                wait_until="commit",
            )
        except (PWError, TimeoutError, OSError) as e:
            print(f"  [!] Ошибка перехода: {e}")
            return False

        if not self._wait_for_captcha(page):
            return False

        time.sleep(self._cfg("parsing", "page_load_delay", default=5))
        return self._wait_for_table(page)

    def _wait_for_table(self, page: Page) -> bool:
        """Ждёт появления таблицы на странице."""
        max_attempts = self._cfg("parsing", "max_table_attempts", default=5)
        table_timeout = self._cfg("parsing", "timeouts", "table_load", default=15) * 1000

        for attempt in range(max_attempts):
            try:
                page.wait_for_selector("table", timeout=table_timeout)
                return True
            except (PWError, TimeoutError, OSError):
                time.sleep(attempt + 1)
                if self._has_captcha(page) and not self._wait_for_captcha(page):
                    return False
        return False

    def _get_table_data(self, page: Page) -> list[dict]:
        """Прокручивает страницу и извлекает данные таблицы."""
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        time.sleep(self._cfg("parsing", "scroll_pause", default=2))
        page.evaluate("window.scrollTo(0, 0)")
        time.sleep(1)
        return self._parse_table(page.content())

    def _find_report(self, page: Page, url: str, period: int, year: int) -> dict | None:
        """
        Общий pipeline: переход → парсинг → поиск отчёта.
        Возвращает dict с данными отчёта или None.
        """
        if not self._navigate_to_page(page, url):
            return None

        data = self._get_table_data(page)
        for row in data:
            if self._row_matches_period(row, period, year):
                file_url, ext = self._extract_file_info(row)
                return {"row": row, "file_url": file_url, "ext": ext}
        return None

    # ── Phase 1: Check ───────────────────────────────────────────────

    def check_company(self, page: Page, url_data: dict, period: int, year: int) -> dict:
        """Фаза 1: Проверяет, есть ли у компании нужный отчёт."""
        name = url_data["name"]
        url = url_data["url"]
        period_short = self._get_period_short(period)
        result = {"found": False, "row": None, "url": url, "name": name}

        report = self._find_report(page, url, period, year)
        if report:
            result["found"] = True
            result["row"] = report["row"]
            result["filename"] = self._make_filename(name, period, year, report["ext"])
            result["file_url"] = report["file_url"]
            print(f"  [+] Найден: {result['filename']}")
        else:
            print(f"  [-] Нет отчёта за {period_short} {year}")

        return result

    # ── Phase 2: Download ────────────────────────────────────────────

    def download_report(self, page: Page, url_data: dict, period: int, year: int) -> bool:
        """Фаза 2: Скачивает отчёт за указанный период."""
        name = url_data["name"]
        period_short = self._get_period_short(period)

        report = self._find_report(page, url_data["url"], period, year)
        if not report:
            print(f"  [-] Отчёт за {period_short} {year} не найден")
            return False

        filename = self._make_filename(name, period, year, report["ext"])
        row_key = f"{name}_{filename}"
        filepath = self.downloads_dir / filename
        # пропускаем, если файл уже есть — и по state.json, и по факту на диске
        if row_key in self.state.get("downloaded", {}) or filepath.exists():
            if row_key not in self.state.get("downloaded", {}):
                self.state.setdefault("downloaded", {})[row_key] = {
                    "url": url_data["url"],
                    "filename": filename,
                    "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
                self._save_state()
            print(f"  [skip] Уже скачан: {filename}")
            return True

        if self._download_file(page, report["file_url"], filepath):
            self.state.setdefault("downloaded", {})[row_key] = {
                "url": url_data["url"],
                "filename": filename,
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            self._save_state()
            return True
        return False

    # ── Missing ──────────────────────────────────────────────────────

    def _save_csv_with_fallback(
        self, rows: list[dict], fieldnames: list[str], target: str
    ) -> str:
        """Сохраняет CSV с fallback при PermissionError. Возвращает фактический путь."""
        try:
            with open(target, "w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)
            return target
        except PermissionError:
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            base, ext = os.path.splitext(target)
            fallback = f"{base}_{ts}{ext}"
            with open(fallback, "w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)
            return fallback

    def _save_missing(self, missing: list[dict], period: int, year: int) -> None:
        """Сохраняет список компаний без нужного отчёта в missing.csv.

        ИНН берётся из постоянного реестра эмитентов: по нему потом можно
        опознать компанию, даже если она переименована в таблице.
        """
        try:
            from src import issuer_registry as reg

            registry = reg.load()
        except (ImportError, OSError):
            registry = {}

        rows = []
        for m in missing:
            name = m["name"]
            try:
                inn = reg.get(registry, name).get("inn", "")
            except NameError:
                inn = ""
            rows.append({
                "компания": name,
                "инн": inn,
                "url": m["url"],
                "период": period,
                "год": year,
                "причина": m.get("reason", "нет отчёта"),
            })
        fieldnames = ["компания", "инн", "url", "период", "год", "причина"]
        target = self.paths.get("missing_file", "missing.csv")
        path = self._save_csv_with_fallback(rows, fieldnames, target)
        print(f"Сохранено в {path}: {len(rows)} компаний")

    # ── Main run ─────────────────────────────────────────────────────

    def _delay(self) -> None:
        """Случайная задержка между запросами."""
        time.sleep(random.uniform(self.delays["min"], self.delays["max"]))

    def run(
        self,
        period: int,
        year: int,
        urls: list[dict] | None = None,
        missing_only: bool = False,
        limit: int | None = None,
    ) -> None:
        """Двухфазное скачивание: проверка + скачивание."""
        if urls is None:
            urls = self._select_urls(period, year, missing_only=missing_only,
                                     limit=limit)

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

        found_companies: list[dict] = []
        missing_companies: list[dict] = []

        with sync_playwright() as pw:
            browser, context, page = self._create_browser(pw)

            # Фаза 1: Проверка
            print(f"\n{'─' * 60}")
            print(f"[ФАЗА 1] Проверка наличия отчётов за {period_short} {year}")
            print(f"{'─' * 60}")

            for i, url_data in enumerate(urls):
                if i > 0:
                    self._delay()

                print(f"\n[{i + 1}/{total}] {url_data['name']}")
                try:
                    result = self.check_company(page, url_data, period, year)
                except (PWError, TimeoutError, OSError) as e:
                    # одна сбойная страница не должна ронять весь прогон
                    print(f"  [!] Ошибка проверки: {e}")
                    missing_companies.append(url_data)
                    continue

                if result["found"]:
                    found_companies.append(result)
                else:
                    missing_companies.append(url_data)

            if missing_companies:
                self._save_missing(missing_companies, period, year)

            print(f"\n{'─' * 60}")
            print(f"[ИТОГ ФАЗЫ 1]")
            print(f"   Найдено: {len(found_companies)} / {total}")
            print(f"   Пропущено: {len(missing_companies)}")
            print(f"{'─' * 60}")

            if not found_companies:
                print("\nНет компаний с нужным отчётом.")
                self._save_browser_state()
                browser.close()
                return

            # Фаза 2: Скачивание
            print(f"\n{'─' * 60}")
            print(f"[ФАЗА 2] Скачивание отчётов")
            print(f"{'─' * 60}")

            downloaded_count = 0
            for i, company in enumerate(found_companies):
                if i > 0:
                    self._delay()

                name = company["name"]
                url_data = {"url": company["url"], "name": name}
                print(f"\n[{i + 1}/{len(found_companies)}] {name}")

                try:
                    print(f"  -> {period_short} {year}")
                    if self.download_report(page, url_data, period, year):
                        downloaded_count += 1

                    print(f"  -> {period_short} {prev_year}")
                    self.download_report(page, url_data, period, prev_year)
                except (PWError, TimeoutError, OSError) as e:
                    print(f"  [!] Ошибка скачивания: {e}")

            self._save_browser_state()
            browser.close()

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

    # ── Legacy run ───────────────────────────────────────────────────

    def run_all(self, urls: list[dict] | None = None, download_files: bool = True) -> None:
        """Скачивает все отчёты со всех страниц (старая логика)."""
        if urls is None:
            urls = self.load_urls()
        total = len(urls)
        print(f"\n[ЗАПУСК] Компаний: {total}, Скачивание: {'да' if download_files else 'нет'}")

        with sync_playwright() as pw:
            browser, context, page = self._create_browser(pw)

            for i, url_data in enumerate(urls):
                if i > 0:
                    self._delay()

                print(f"\n[{i + 1}/{total}] {url_data['name']}")
                if not self._navigate_to_page(page, url_data["url"]):
                    continue

                if download_files:
                    data = self._get_table_data(page)
                    for row in data:
                        file_url, ext = self._extract_file_info(row)
                        period_text = self._get_period_text(row)
                        filename = self._make_filename_from_period_text(
                            url_data["name"], period_text, ext
                        )
                        filepath = self.downloads_dir / filename
                        self._download_file(page, file_url, filepath)

            self._save_browser_state()
            browser.close()

    # ── Unpack ───────────────────────────────────────────────────────

    def unpack_downloads(self) -> None:
        """Распаковывает все архивы в downloads/."""
        from unpack import unpack_all

        unpack_all(
            downloads_dir=self.paths["downloads_dir"],
            delete_archive=self._cfg("unpack", "delete_archive", default=True),
            log_file=self.paths.get("unpack_log", "logs/unpack.log"),
        )
