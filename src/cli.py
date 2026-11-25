"""Command-line interface for e-disclosure monitor."""
import logging
import sys
from pathlib import Path
from typing import List, Optional

import typer
from loguru import logger as loguru_logger

from src.config import settings
from src.database import init_db
from src.ids_loader import load_ids
from src.monitor import Monitor

app = typer.Typer(help="E-Disclosure.ru monitoring tool")


def _setup_logging():
    settings.log_file.parent.mkdir(parents=True, exist_ok=True)
    loguru_logger.remove()
    loguru_logger.add(
        sys.stderr,
        level=settings.logging.level,
        format=settings.logging.format,
        colorize=True,
    )
    loguru_logger.add(
        settings.log_file,
        level=settings.logging.level,
        format=settings.logging.format,
        rotation=settings.logging.rotation,
        retention=settings.logging.retention,
        encoding="utf-8",
    )


def _load_ids(ids_file: Optional[Path]) -> List[int]:
    path = ids_file or settings.ids_file
    return load_ids(path)


@app.command()
def init_db_command():
    """Create database tables."""
    _setup_logging()
    init_db()
    loguru_logger.info("Database initialized.")


@app.command()
def check(
    ids_file: Optional[Path] = typer.Option(None, "--ids-file", "-i", help="Path to IDs file"),
    periods: Optional[List[int]] = typer.Option(None, "--periods", "-p", help="Allowed periods (e.g. 3 6 9 12)"),
):
    """Check emitters for new reports without downloading."""
    _setup_logging()
    ids = _load_ids(ids_file)
    monitor = Monitor(ids=ids, periods=periods)
    summary = monitor.check()
    loguru_logger.info(f"Check complete: {summary}")
    typer.echo(summary)


@app.command()
def download(
    ids_file: Optional[Path] = typer.Option(None, "--ids-file", "-i", help="Path to IDs file"),
    periods: Optional[List[int]] = typer.Option(None, "--periods", "-p", help="Allowed periods (e.g. 3 6 9 12)"),
):
    """Check emitters and download missing reports."""
    _setup_logging()
    ids = _load_ids(ids_file)
    monitor = Monitor(ids=ids, periods=periods)
    summary = monitor.download()
    loguru_logger.info(f"Download complete: {summary}")
    typer.echo(summary)


@app.command()
def list_ids(ids_file: Optional[Path] = typer.Option(None, "--ids-file", "-i")):
    """List IDs that will be processed."""
    ids = _load_ids(ids_file)
    for sid in ids:
        typer.echo(sid)


if __name__ == "__main__":
    app()
