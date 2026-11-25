"""SQLAlchemy ORM models for reports and downloads."""
from datetime import date, datetime
from sqlalchemy import (
    Integer, String, Date, DateTime, ForeignKey, UniqueConstraint, Index, Text
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.database import Base


class Report(Base):
    """Report metadata from e-disclosure.ru."""
    __tablename__ = "reports"
    __table_args__ = (
        UniqueConstraint(
            "source_id", "doc_type", "report_date", "period_month", "period_year",
            name="uq_report_unique"
        ),
        Index("ix_reports_source_checked", "source_id", "last_checked"),
        Index("ix_reports_period", "period_year", "period_month"),
        {"comment": "Reports parsed from e-disclosure.ru"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_id: Mapped[int] = mapped_column(Integer, nullable=False, comment="Emitter ID from URL")
    company_name: Mapped[str] = mapped_column(String(500), nullable=False)
    doc_type: Mapped[str] = mapped_column(String(200), nullable=False, comment="Full type name from site")
    type_short: Mapped[str] = mapped_column(String(50), nullable=False, comment="Short code: quarterly/annual")
    report_date: Mapped[date] = mapped_column(Date, nullable=False, comment="Date of report (reporting date)")
    period_month: Mapped[int] = mapped_column(Integer, nullable=False, comment="3, 6, 9, 12")
    period_year: Mapped[int] = mapped_column(Integer, nullable=False)
    file_url: Mapped[str] = mapped_column(String(1000), nullable=False, unique=True, comment="Direct download URL")
    file_size: Mapped[str | None] = mapped_column(String(50), comment="Size as displayed on site")
    publish_date: Mapped[date | None] = mapped_column(Date, comment="Publication date on site")
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    last_checked: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    downloads: Mapped[list["Download"]] = relationship(back_populates="report", cascade="all, delete-orphan")

    def __repr__(self) -> str:
        return f"<Report(id={self.id}, source={self.source_id}, period={self.period_year}-{self.period_month:02d}, type={self.type_short})>"


class Download(Base):
    """Downloaded file tracking."""
    __tablename__ = "downloads"
    __table_args__ = (
        Index("ix_downloads_report", "report_id"),
        {"comment": "Downloaded files history"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("reports.id", ondelete="CASCADE"), nullable=False)
    file_path: Mapped[str] = mapped_column(String(1000), nullable=False, comment="Local filesystem path")
    file_hash: Mapped[str | None] = mapped_column(String(64), comment="SHA256 hash of file")
    downloaded_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)

    report: Mapped["Report"] = relationship(back_populates="downloads")

    def __repr__(self) -> str:
        return f"<Download(report_id={self.report_id}, path={self.file_path})>"