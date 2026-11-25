"""High-level orchestrator: parse IDs, fetch pages, store, download."""
import logging
from typing import List, Optional

from src.browser import BrowserSession
from src.config import settings
from src.database import get_db
from src.downloader import Downloader
from src.ids_loader import load_ids
from src.models import Report
from src.parser import ReportParser
from src.storage import Storage

logger = logging.getLogger(__name__)


class Monitor:
    """End-to-end pipeline for e-disclosure.ru monitoring."""

    def __init__(
        self,
        ids: Optional[List[int]] = None,
        periods: Optional[List[int]] = None,
        download_enabled: bool = False,
    ):
        self.ids = ids or load_ids(settings.ids_file)
        self.periods = set(periods or settings.parsing.allowed_periods)
        self.download_enabled = download_enabled
        self.session: Optional[BrowserSession] = None
        self.downloader: Optional[Downloader] = None

    def run(self) -> dict:
        """Run full pipeline. Returns summary."""
        summary = {
            "ids_checked": len(self.ids),
            "reports_found": 0,
            "new_reports": 0,
            "downloaded": 0,
            "errors": [],
        }

        with BrowserSession() as session:
            self.session = session
            if self.ids:
                session.prime_session(self.ids[0])

            self.downloader = Downloader(cookies=session.get_cookies())

            with get_db() as db:
                storage = Storage(db)

                for source_id in self.ids:
                    try:
                        found, new = self._process_id(source_id, storage)
                        summary["reports_found"] += found
                        summary["new_reports"] += new
                    except Exception as exc:
                        msg = f"source_id={source_id}: {exc}"
                        logger.exception(msg)
                        summary["errors"].append(msg)

                db.commit()

        return summary

    def _process_id(self, source_id: int, storage: Storage) -> tuple[int, int]:
        html = self.session.fetch_page(source_id)
        records = ReportParser(source_id).parse(html)

        reports = storage.upsert_reports(records)
        to_download = storage.filter_new_for_download(reports, list(self.periods))

        downloaded = 0
        if self.download_enabled:
            for report in to_download:
                try:
                    file_path, file_hash = self.downloader.download(report)
                    storage.mark_downloaded(report, str(file_path), file_hash)
                    downloaded += 1
                except Exception as exc:
                    logger.error(f"Failed to download {report.file_url}: {exc}")

        return len(reports), len(to_download) if self.download_enabled else 0

    def check(self) -> dict:
        """Parse and store reports without downloading."""
        self.download_enabled = False
        return self.run()

    def download(self) -> dict:
        """Parse, store, and download missing reports."""
        self.download_enabled = True
        return self.run()
