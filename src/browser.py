"""Browser session management with Playwright: single CAPTCHA solve, multi-page navigation."""
import time
import logging
from contextlib import contextmanager
from typing import Optional
from playwright.sync_api import sync_playwright, Browser, BrowserContext, Page, Response

from src.config import settings

logger = logging.getLogger(__name__)


class BrowserSession:
    """
    Manages a single browser session for the entire scraping run.
    Solves CAPTCHA once on the first page, then reuses authenticated context.
    """

    def __init__(self):
        self._playwright = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None
        self._captcha_solved = False

    def __enter__(self) -> "BrowserSession":
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def start(self) -> None:
        """Launch browser and create context with anti-detection settings."""
        logger.info("Starting browser session...")
        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(
            headless=settings.browser.headless,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--disable-dev-shm-usage",
                "--no-sandbox",
            ],
        )
        self._context = self._browser.new_context(
            user_agent=settings.browser.user_agent,
            viewport={"width": settings.browser.viewport_width, "height": settings.browser.viewport_height},
            locale=settings.browser.locale,
            timezone_id=settings.browser.timezone_id,
            accept_downloads=True,
        )
        # Anti-detection script
        self._context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            window.chrome = { runtime: {} };
        """)
        self._page = self._context.new_page()
        logger.info("Browser session ready.")

    def close(self) -> None:
        """Clean shutdown."""
        logger.info("Closing browser session...")
        if self._page:
            self._page.close()
        if self._context:
            self._context.close()
        if self._browser:
            self._browser.close()
        if self._playwright:
            self._playwright.stop()
        logger.info("Browser session closed.")

    @property
    def page(self) -> Page:
        if not self._page:
            raise RuntimeError("Browser not started. Call start() or use context manager.")
        return self._page

    @property
    def context(self) -> BrowserContext:
        if not self._context:
            raise RuntimeError("Browser not started.")
        return self._context

    def build_url(self, source_id: int) -> str:
        """Construct target URL for given emitter ID."""
        return f"{settings.site.base_url}?id={source_id}&type={settings.site.type_param}"

    def prime_session(self, first_source_id: int) -> None:
        """
        Navigate to first URL and wait for manual CAPTCHA solution.
        Must be called once before scraping multiple IDs.
        """
        url = self.build_url(first_source_id)
        logger.info(f"Priming session on first URL: {url}")
        self._navigate_and_wait_captcha(url)
        self._captcha_solved = True
        logger.info("Session primed (CAPTCHA solved). Ready for batch scraping.")

    def fetch_page(self, source_id: int) -> str:
        """
        Navigate to emitter page and return fully rendered HTML.
        Assumes session is already primed (CAPTCHA solved).
        """
        if not self._captcha_solved:
            logger.warning("Session not primed! Call prime_session() first.")
            self.prime_session(source_id)

        url = self.build_url(source_id)
        logger.debug(f"Fetching page for source_id={source_id}: {url}")
        self._navigate(url)
        self._wait_for_table()
        return self.page.content()

    def _navigate(self, url: str) -> Response:
        """Navigate with timeout and wait for DOM ready."""
        response = self.page.goto(
            url,
            timeout=settings.parsing.timeout_goto,
            wait_until="domcontentloaded",
        )
        if not response or not response.ok:
            raise RuntimeError(f"Navigation failed: {response.status if response else 'No response'} for {url}")
        return response

    def _navigate_and_wait_captcha(self, url: str) -> None:
        """Navigate and block until CAPTCHA is solved (detected by URL change)."""
        self._navigate(url)
        self._wait_for_captcha_resolution()
        # Extra wait for full load after CAPTCHA
        self.page.wait_for_load_state("networkidle", timeout=settings.parsing.timeout_network_idle)

    def _wait_for_captcha_resolution(self) -> None:
        """Wait until CAPTCHA-related keywords disappear from URL."""
        start = time.time()
        keywords = settings.site.captcha_keywords

        while time.time() - start < settings.parsing.timeout_captcha_wait / 1000:
            current_url = self.page.url.lower()
            if not any(kw in current_url for kw in keywords):
                logger.info("CAPTCHA resolved (URL clean).")
                return
            logger.info("CAPTCHA detected. Waiting for manual resolution...")
            time.sleep(3)

        raise TimeoutError(f"CAPTCHA not resolved within {settings.parsing.timeout_captcha_wait/1000:.0f}s")

    def _wait_for_table(self) -> None:
        """Wait for the reports table to appear."""
        self.page.wait_for_selector(
            settings.site.selectors_table,
            timeout=settings.parsing.timeout_table_load,
            state="attached",
        )
        # Small buffer for data rendering
        time.sleep(1.5)

    def get_cookies(self) -> list[dict]:
        """Export cookies for use in httpx downloader."""
        return self.context.cookies()


def create_browser_session() -> BrowserSession:
    """Factory for dependency injection."""
    return BrowserSession()