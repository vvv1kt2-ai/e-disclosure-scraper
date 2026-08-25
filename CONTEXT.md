# e-disclosure.ru Scraper — Контекст проекта

## Что это
Скрапер финансовой отчётности компаний с сайта [e-disclosure.ru](https://e-disclosure.ru). Скачивает отчёты (ZIP/RAR → PDF), распаковывает, переименовывает.

## Доменная модель

- **Отчёт** — PDF-файл с бухгалтерской отчётностью за период
- **Архив** — ZIP/RAR со страницы компании. Содержит 1+ PDF + иногда подписи (.p7s/.sig)
- **Период** — числом: 3/6/9 (квартальные) или 12 (годовой)
- **Компания** — эмитент с URL вида `e-disclosure.ru/portal/files.aspx?id=XXXX&type=3`

## Двухфазная логика

```
python main.py --period 6 --year 2026
```

**Фаза 1 (проверка):**
- Парсим таблицу каждой компании из `urls.csv`
- Ищем отчёт с нужным периодом + годом (`_row_matches_period()`)
- Есть → очередь на скачивание
- Нет → `missing.csv`

**Фаза 2 (скачивание):**
- Скачиваем целевой отчёт (6мес 2026) + прошлый год (6мес 2025)
- ZIP/RAR → распаковка → самый большой PDF → переименование
- Плоская структура: `downloads/СПМК_6мес_2026.pdf`
- Архив удаляется

## Структура файлов

```
data-scraping/
├── main.py            # Точка входа (--period, --year, --unpack, --all)
├── scraper.py         # DisclosureScraper: парсинг, скачивание, капча
├── unpack.py          # Распаковка ZIP/RAR (7-Zip для RAR)
├── config.yaml        # Конфигурация
├── urls.csv           # Список компаний (url, name)
├── requirements.txt   # Зависимости
├── .env.example       # Шаблон переменных окружения
├── state.json         # [runtime] Состояние скачивания
├── missing.csv        # [runtime] Компании без отчёта
├── results.csv        # [runtime] Результаты парсинга
├── downloads/         # [runtime] Скачанные PDF
└── logs/              # [runtime] Логи распаковки
```

## Ключевые методы

### scraper.py — DisclosureScraper
- `_row_matches_period(row, period, year)` — проверяет строку таблицы на соответствие периоду
- `check_company(page, url_data, period, year)` — фаза 1: проверка наличия отчёта
- `download_report(page, url_data, period, year)` — фаза 2: скачивание отчёта
- `_wait_for_captcha(page)` — 3 способа обнаружения капчи (URL, таблица, контент)
- `_navigate_to_page(page, url)` — переход + капча + ожидание таблицы
- `_make_filename(company, period, year, ext)` — генерация имени файла
- `run(period, year, ...)` — основной двухфазный запуск
- `run_all(urls, ...)` — старый режим (все отчёты)

### unpack.py
- `unpack_archive(archive_path, ...)` — распаковка одного архива
- `unpack_all(...)` — распаковка всех архивов в downloads/
- `parse_archive_name(filename)` — извлечение компании/периода/года из имени
- `pick_largest_pdf(files)` — выбор самого большого PDF
- `_find_7zip()` — поиск 7z.exe на системе

### main.py — CLI
- `--period N --year YYYY` — двухфазный режим
- `--missing-only` — повторная проверка пропущенных
- `--unpack` — только распаковка
- `--all` — старый режим
- `--count N` — N компаний
- `--dry-run` — список URL без обработки

## Конфигурация (config.yaml)

```yaml
delays:
  min: 10        # минимальная задержка между запросами (сек)
  max: 30        # максимальная задержка
  after_captcha: 5

unpack:
  pick_strategy: largest    # самый большой PDF = отчёт
  delete_archive: true

download:
  retries: 3
  timeout: 60.0
```

## Капча
- Появляется при первом запросе, потом исчезает
- Сайт: `xpvnsulc` в URL
- Обнаружение: URL + наличие таблицы + изменение контента
- Решение: ручное в окне браузера (120 сек таймаут)

## Текущее состояние (25.08.2026)
- 87 компаний в urls.csv (только type=3)
- ~70 компаний с полным комплектом (6мес 2026 + 6мес 2025)
- 23 компании без отчёта за 6мес 2026 (ещё не опубликовали)
- 64 PDF скачано и распаковано

## Зависимости
- playwright, beautifulsoup4, lxml, PyYAML, rarfile
- 7-Zip (для RAR-файлов, путь: `C:\Program Files\7-Zip\7z.exe`)

## Known issues
- RAR-файлы требуют 7-Zip (нестандартная зависимость)
- Капча появляется чаще при большом количестве запросов
- Некоторые PDF в архивах с кракозябрами в именах (кодировка)
- `Энерготехсервис` — 5 PDF в архиве, выбран самый большой (4182 КБ)

## Git
- Инициализирован: `git init` в D:\data-scraping
- .gitignore: downloads/, logs/, state.json, missing.csv, results.csv, src/, tests/
- Remote: не настроен (нужно создать репозиторий на GitHub)
