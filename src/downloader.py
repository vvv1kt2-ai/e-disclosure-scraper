"""Downloader: stream files via httpx using browser cookies."""
import hashlib
import logging
import re
from pathlib import Path
from typing import Optional

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

from src.config import settings
from src.models import Report

logger = logging.getLogger(__name__)


class Downloader:
    """Download report ZIPs with browser cookies, retries, and semantic naming."""

    def __init__(self, cookies: Optional[list[dict]] = None, download_dir: Optional[Path] = None):
        self.cookies = cookies or []
        self.download_dir = download_dir or settings.download_dir
        self.download_dir.mkdir(parents=True, exist_ok=True)

    def _build_filename(self, report: Report) -> str:
        """Build semantic filename from template."""
        template = settings.download.filename_template
        ext = Path(report.file_url).suffix.lstrip(".") or "zip"

        filename = template.format(
            company=report.company_name,
            year=report.period_year,
            month=report.period_month,
            type_short=report.type_short,
            ext=ext,
        )

        # Sanitize Windows filename
        filename = re.sub(r'[\\/:*?"<>|]', "_", filename)

        max_len = settings.download.max_filename_length
        if len(filename) > max_len:
            stem, _ = filename.rsplit(".", 1)
            filename = f"{stem[:max_len - len(ext) - 1]}.{ext}"

        return filename

    def _cookies_to_httpx(self) -> dict[str, str]:
        return {c["name"]: c["value"] for c in self.cookies if "name" in c and "value" in c}

    @retry(
        stop=stop_after_attempt(settings.download.retries),
        wait=wait_exponential(multiplier=settings.download.retry_backoff, min=1, max=30),
        reraise=True,
    )
    def download(self, report: Report) -> tuple[Path, Optional[str]]:
        """Download report file and return (path, sha256)."""
        filename = self._build_filename(report)
        file_path = self.download_dir / filename

        if file_path.exists():
            logger.warning(f"File already exists, overwriting: {file_path}")

        headers = {
            "User-Agent": settings.browser.user_agent,
            "Accept": "application/zip,application/octet-stream,*/*",
            "Referer": settings.site.base_url,
        }

        cookies = self._cookies_to_httpx()
        timeout = httpx.Timeout(settings.download.timeout)

        logger.info(f"Downloading {report.file_url} -> {file_path.name}")

        with httpx.Client(headers=headers, cookies=cookies, timeout=timeout, follow_redirects=True) as client:
            with client.stream("GET", report.file_url) as response:
                response.raise_for_status()
                sha256 = hashlib.sha256()
                with open(file_path, "wb") as f:
                    for chunk in response.iter_bytes(chunk_size=8192):
                        if chunk:
                            f.write(chunk)
                            sha256.update(chunk)

        digest = sha256.hexdigest()
        logger.info(f"Downloaded {file_path.name} ({digest[:16]}...)")
        return file_path, digest
