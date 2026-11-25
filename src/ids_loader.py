"""Load emitter IDs from CSV/TXT files."""
import csv
import logging
from pathlib import Path
from typing import List

from src.config import settings

logger = logging.getLogger(__name__)

# Common column names for emitter ID in user spreadsheets
ID_COLUMNS = {"id", "ID", "Id", "iD", "№", "номер", "number", "source_id"}


def load_ids(path: Path) -> List[int]:
    """Load emitter IDs from a text/CSV file. Handles empty rows and headers."""
    ids: List[int] = []

    if not path.exists():
        raise FileNotFoundError(f"IDs file not found: {path}")

    text = path.read_text(encoding="utf-8-sig")
    lines = [line for line in text.splitlines() if line.strip()]

    # Try CSV first if it looks like a table
    if "," in text:
        try:
            reader = csv.DictReader(lines)
            if reader.fieldnames:
                id_column = next(
                    (col for col in reader.fieldnames if col.strip() in ID_COLUMNS),
                    None,
                )
                if id_column:
                    for row in reader:
                        raw = (row.get(id_column) or "").strip()
                        if raw:
                            try:
                                ids.append(int(raw))
                            except ValueError:
                                logger.warning(f"Skipping non-numeric ID: {raw}")
                    logger.info(f"Loaded {len(ids)} IDs from CSV column '{id_column}': {path}")
                    return ids
        except Exception as exc:
            logger.debug(f"CSV parsing failed, falling back to plain text: {exc}")

    # Fallback: plain text, one ID per line
    for line in lines:
        line = line.strip()
        if line.startswith("#"):
            continue
        try:
            ids.append(int(line))
        except ValueError:
            logger.warning(f"Skipping non-numeric line: {line}")

    logger.info(f"Loaded {len(ids)} IDs from text file: {path}")
    return ids


def load_ids_from_default() -> List[int]:
    return load_ids(settings.ids_file)
