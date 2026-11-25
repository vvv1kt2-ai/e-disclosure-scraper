"""Unit tests for ReportParser."""
from datetime import date

import pytest

from src.parser import ReportParser, ReportRecord


SAMPLE_HTML = """
<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body>
<div class="infoblock"><h2>ПАО "ТГК-14"</h2></div>
<table class="zebra noBorderTbl centerHeader files-table">
    <tbody>
        <tr>
            <th class="row-number-header">№</th>
            <th class="type-header">Тип документа</th>
            <th>Отчетный период</th>
            <th>Дата размещения</th>
            <th>Дата основания</th>
            <th class="file-header">Файл</th>
        </tr>
        <tr>
            <td class="row-number-cell">1</td>
            <td class="type-cell">Промежуточная бухгалтерская отчетность (все формы)</td>
            <td>2026, 6 месяцев</td>
            <td class="date-cell">30.07.2026</td>
            <td class="date-cell">31.07.2026</td>
            <td class="file-cell">
                <a class="file-link" href="https://e-disclosure.ru/portal/FileLoad.ashx?Fileid=1940560" data-fileid="1940560">
                    zip, 9.1 Мб
                </a>
            </td>
        </tr>
        <tr>
            <td class="row-number-cell">2</td>
            <td class="type-cell">Промежуточная бухгалтерская отчетность (все формы)</td>
            <td>2026, 3 месяца</td>
            <td class="date-cell">29.04.2026</td>
            <td class="date-cell">30.04.2026</td>
            <td class="file-cell">
                <a class="file-link" href="/portal/FileLoad.ashx?Fileid=1925211" data-fileid="1925211">
                    zip, 1.61 Мб
                </a>
            </td>
        </tr>
        <tr>
            <td class="row-number-cell">3</td>
            <td class="type-cell">Годовая бухгалтерская отчетность (все формы)</td>
            <td>2025</td>
            <td class="date-cell">28.04.2026</td>
            <td class="date-cell">29.04.2026</td>
            <td class="file-cell">
                <a class="file-link" href="https://e-disclosure.ru/portal/FileLoad.ashx?Fileid=1924239" data-fileid="1924239">
                    zip, 4 Мб
                </a>
            </td>
        </tr>
    </tbody>
</table>
</body>
</html>
"""


def test_parse_full_page():
    parser = ReportParser(source_id=39386)
    records = parser.parse(SAMPLE_HTML)

    assert len(records) == 3

    assert records[0] == ReportRecord(
        source_id=39386,
        company_name='ПАО ТГК-14',
        doc_type='Промежуточная бухгалтерская отчетность (все формы)',
        type_short='quarterly',
        report_date=date(2026, 7, 30),
        period_month=6,
        period_year=2026,
        file_url='https://e-disclosure.ru/portal/FileLoad.ashx?Fileid=1940560',
        file_size='zip, 9.1 Мб',
        publish_date=date(2026, 7, 31),
    )

    # relative URL must be expanded
    assert records[1].file_url == 'https://e-disclosure.ru/portal/FileLoad.ashx?Fileid=1925211'
    assert records[1].period_month == 3

    # annual report
    assert records[2].type_short == 'annual'
    assert records[2].period_month == 12
    assert records[2].period_year == 2025


def test_parse_period_quarterly():
    assert ReportParser._parse_period('2026, 6 месяцев') == (2026, 6)
    assert ReportParser._parse_period('2024, 3 месяца') == (2024, 3)
    assert ReportParser._parse_period('2025, 9 месяцев') == (2025, 9)


def test_parse_period_annual():
    assert ReportParser._parse_period('2025') == (2025, 12)


def test_parse_period_invalid():
    assert ReportParser._parse_period('') == (None, None)
    assert ReportParser._parse_period('неизвестно') == (None, None)
    assert ReportParser._parse_period('2025, 15 месяцев') == (None, None)


def test_parse_date():
    assert ReportParser._parse_date('30.07.2026') == date(2026, 7, 30)
    assert ReportParser._parse_date('bad-date') is None


def test_company_name_cleaned():
    parser = ReportParser(source_id=1)
    name = parser._extract_company_name(ReportParser._to_soup(
        '<div class="infoblock"><h2>  ПАО «ТГК-14»  </h2></div>'
    ))
    assert name == 'ПАО ТГК-14'
