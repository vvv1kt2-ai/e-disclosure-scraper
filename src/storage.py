"""Storage layer: upsert reports, track downloads, query new records."""
from datetime import datetime
from typing import List, Optional

from sqlalchemy import select, func
from sqlalchemy.orm import Session

from src.models import Report, Download
from src.parser import ReportRecord


class Storage:
    """Database operations for reports and downloads."""

    def __init__(self, db: Session):
        self.db = db

    def upsert_reports(self, records: List[ReportRecord]) -> List[Report]:
        """Insert new reports or update existing ones."""
        saved = []
        for rec in records:
            stmt = select(Report).where(
                Report.source_id == rec.source_id,
                Report.doc_type == rec.doc_type,
                Report.report_date == rec.report_date,
                Report.period_month == rec.period_month,
                Report.period_year == rec.period_year,
            )
            existing = self.db.execute(stmt).scalar_one_or_none()

            if existing:
                existing.file_url = rec.file_url
                existing.file_size = rec.file_size
                existing.publish_date = rec.publish_date
                existing.last_checked = datetime.utcnow()
                saved.append(existing)
            else:
                report = Report(
                    source_id=rec.source_id,
                    company_name=rec.company_name,
                    doc_type=rec.doc_type,
                    type_short=rec.type_short,
                    report_date=rec.report_date,
                    period_month=rec.period_month,
                    period_year=rec.period_year,
                    file_url=rec.file_url,
                    file_size=rec.file_size,
                    publish_date=rec.publish_date,
                )
                self.db.add(report)
                saved.append(report)

        self.db.flush()
        return saved

    def filter_new_for_download(
        self,
        reports: List[Report],
        allowed_periods: List[int],
    ) -> List[Report]:
        """Filter reports: allowed period AND not already downloaded."""
        return [
            r for r in reports
            if r.period_month in allowed_periods and not self.is_downloaded(r.file_url)
        ]

    def is_downloaded(self, file_url: str) -> bool:
        """Check if a report with this file_url already has a download record."""
        subq = (
            select(Download.id)
            .where(Download.report_id == Report.id)
            .correlate(Report)
            .exists()
        )
        stmt = select(Report).where(Report.file_url == file_url).where(subq)
        return self.db.execute(stmt).scalar_one_or_none() is not None

    def mark_downloaded(self, report: Report, file_path: str, file_hash: Optional[str] = None) -> Download:
        """Record successful download."""
        download = Download(
            report_id=report.id,
            file_path=file_path,
            file_hash=file_hash,
        )
        self.db.add(download)
        self.db.flush()
        return download

    def get_reports_by_source(
        self,
        source_id: int,
        periods: Optional[List[int]] = None,
    ) -> List[Report]:
        """Query reports for a source, optionally filtered by period."""
        stmt = select(Report).where(Report.source_id == source_id)
        if periods:
            stmt = stmt.where(Report.period_month.in_(periods))
        stmt = stmt.order_by(Report.period_year.desc(), Report.period_month.desc())
        return list(self.db.execute(stmt).scalars().all())

    def get_stats(self) -> dict:
        """Basic statistics."""
        total = self.db.execute(select(func.count(Report.id))).scalar()
        downloaded = self.db.execute(select(func.count(Download.id))).scalar()
        sources = self.db.execute(select(func.count(func.distinct(Report.source_id)))).scalar()
        return {"total_reports": total, "downloaded": downloaded, "sources": sources}
