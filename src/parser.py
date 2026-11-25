"""HTML parsing logic: extract ReportRecord from page content."""
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

from bs4 import BeautifulSoup, Tag

from src.config import settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReportRecord:
    """Normalized report data ready for storage."""
    source_id: int
    company_name: str
    doc_type: str
    type_short: str
    report_date: date
    period_month: int
    period_year: int
    file_url: str
    file_size: str
    publish_date: Optional[date]


class ReportParser:
    """Parse e-disclosure.ru HTML into structured ReportRecord list."""

    # Mapping of full doc_type to short codes used in filenames
    TYPE_MAP = {
        "Промежуточная бухгалтерская отчетность (все формы)": "quarterly",
        "Годовая бухгалтерская отчетность (все формы)": "annual",
    }

    # Column indices (0-based) for the real site table:
    # 0 № | 1 Тип документа | 2 Отчетный период | 3 Дата размещения |
    # 4 Дата основания | 5 Файл (link + size text inside one cell)
    COL_DOC_TYPE = 1
    COL_PERIOD = 2
    COL_REPORT_DATE = 3
    COL_PUBLISH_DATE = 4
    COL_FILE = 5

    def __init__(self, source_id: int):
        self.source_id = source_id

    def parse(self, html: str) -> list[ReportRecord]:
        soup = BeautifulSoup(html, "lxml")

        company_name = self._extract_company_name(soup)
        if not company_name:
            raise ValueError(f"Company name not found for source_id={self.source_id}")

        table = self._find_table(soup)
        if not table:
            raise ValueError(f"Reports table not found for source_id={self.source_id}")

        records: list[ReportRecord] = []
        for row in table.find_all("tr")[1:]:  # skip header
            record = self._parse_row(row, company_name)
            if record:
                records.append(record)

        logger.info(f"Parsed {len(records)} reports for source_id={self.source_id}")
        return records

    def _extract_company_name(self, soup: BeautifulSoup) -> Optional[str]:
        selector = settings.site.selectors_company_name
        elem = soup.select_one(selector)
        if not elem:
            return None
        name = elem.get_text(strip=True)
        name = name.replace('"', "").replace("«", "").replace("»", "")
        name = re.sub(r"\s+", " ", name).strip()
        return name

    def _find_table(self, soup: BeautifulSoup) -> Optional[Tag]:
        # Prefer the exact table class used on the site
        table = soup.select_one("table.files-table")
        if table:
            return table

        # Fallback: any table whose headers mention document type / period
        for table in soup.find_all("table"):
            headers = [th.get_text(strip=True) for th in table.find_all("th")]
            if any("Тип документа" in h or "Отчетный период" in h for h in headers):
                return table
        return None

    def _parse_row(self, row: Tag, company_name: str) -> Optional[ReportRecord]:
        cells = row.find_all("td")
        min_cells = max(self.COL_DOC_TYPE, self.COL_PERIOD, self.COL_REPORT_DATE, self.COL_FILE) + 1
        if len(cells) < min_cells:
            return None

        doc_type = cells[self.COL_DOC_TYPE].get_text(strip=True)
        period_raw = cells[self.COL_PERIOD].get_text(strip=True)
        report_date_str = cells[self.COL_REPORT_DATE].get_text(strip=True)
        publish_date_str = cells[self.COL_PUBLISH_DATE].get_text(strip=True)

        link_elem = cells[self.COL_FILE].find("a", href=True)
        if not link_elem:
            return None

        file_url = link_elem["href"]
        if isinstance(file_url, list):
            file_url = file_url[0]
        file_url = str(file_url).strip()
        if file_url.startswith("/"):
            file_url = f"https://e-disclosure.ru{file_url}"

        file_size = cells[self.COL_FILE].get_text(strip=True)

        report_date = self._parse_date(report_date_str)
        publish_date = self._parse_date(publish_date_str) if publish_date_str else None
        if not report_date:
            return None

        period_year, period_month = self._parse_period(period_raw)
        if not period_year or not period_month:
            return None

        type_short = self.TYPE_MAP.get(doc_type, "unknown")

        return ReportRecord(
            source_id=self.source_id,
            company_name=company_name,
            doc_type=doc_type,
            type_short=type_short,
            report_date=report_date,
            period_month=period_month,
            period_year=period_year,
            file_url=file_url,
            file_size=file_size,
            publish_date=publish_date,
        )

    @staticmethod
    def _parse_date(date_str: str) -> Optional[date]:
        """Parse DD.MM.YYYY."""
        try:
            return datetime.strptime(date_str.strip(), "%d.%m.%Y").date()
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _parse_period(period_raw: str) -> tuple[Optional[int], Optional[int]]:
        """
        Parse period string to (year, month).

        Formats:
        - "2026, 6 месяцев" -> (2026, 6)
        - "2025" -> (2025, 12)
        - "2024, 3 месяца" -> (2024, 3)
        """
        if not period_raw:
            return None, None

        text = period_raw.strip()

        # Quarterly: contains comma and "месяц"
        if "," in text and "месяц" in text:
            try:
                year_part, month_part = text.split(",", 1)
                year = int(year_part.strip())
                month_match = re.search(r"(\d+)\s*месяц", month_part)
                if month_match:
                    month = int(month_match.group(1))
                    if month in settings.parsing.allowed_periods:
                        return year, month
            except (ValueError, AttributeError):
                pass

        # Annual: just year
        try:
            year = int(text)
            return year, 12
        except ValueError:
            pass

        return None, None

    @staticmethod
    def _to_soup(html: str) -> BeautifulSoup:
        """Test helper: create soup from snippet."""
        return BeautifulSoup(html, "lxml")
