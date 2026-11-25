"""Configuration management with Pydantic Settings."""
from pathlib import Path
from typing import List
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseSettings):
    host: str = "localhost"
    port: int = 5432
    name: str = "edisclosure_monitor"
    user: str = "postgres"
    password: str = "postgres"
    pool_size: int = 5

    @property
    def url(self) -> str:
        return f"postgresql+psycopg2://{self.user}:{self.password}@{self.host}:{self.port}/{self.name}"


class SiteSettings(BaseSettings):
    base_url: str = "https://e-disclosure.ru/portal/files.aspx"
    type_param: int = 3
    selectors_company_name: str = ".infoblock h2"
    selectors_table: str = "table"
    selectors_table_row: str = "tr"
    selectors_table_cell: str = "td"
    selectors_file_link: str = "a[href*='FileLoad']"
    captcha_keywords: List[str] = ["xpvnsulc", "captcha"]


class ParsingSettings(BaseSettings):
    allowed_periods: List[int] = [3, 6, 9, 12]
    timeout_goto: int = 90000
    timeout_table_load: int = 15000
    timeout_captcha_wait: int = 120000
    timeout_network_idle: int = 30000


class DownloadSettings(BaseSettings):
    directory: str = "downloads"
    filename_template: str = "{company} - {year}-{month:02d} - {type_short}.{ext}"
    max_filename_length: int = 200
    retries: int = 3
    retry_backoff: float = 2.0
    timeout: float = 60.0


class BrowserSettings(BaseSettings):
    headless: bool = False
    user_agent: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    viewport_width: int = 1366
    viewport_height: int = 768
    locale: str = "ru-RU"
    timezone_id: str = "Europe/Moscow"


class LoggingSettings(BaseSettings):
    level: str = "INFO"
    file: str = "logs/monitor.log"
    rotation: str = "10 MB"
    retention: str = "7 days"
    format: str = "<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",
    )

    database: DatabaseSettings = DatabaseSettings()
    site: SiteSettings = SiteSettings()
    parsing: ParsingSettings = ParsingSettings()
    download: DownloadSettings = DownloadSettings()
    browser: BrowserSettings = BrowserSettings()
    logging: LoggingSettings = LoggingSettings()

    @property
    def base_dir(self) -> Path:
        return Path(__file__).parent.parent

    @property
    def download_dir(self) -> Path:
        return self.base_dir / self.download.directory

    @property
    def log_file(self) -> Path:
        return self.base_dir / self.logging.file

    @property
    def ids_file(self) -> Path:
        return self.base_dir / "data" / "ids.txt"


settings = Settings()
