"""Central place for file paths and settings.

Every other module imports paths from here, so if a folder ever moves
we only change it in one place.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

# This file is src/distress_radar/config.py, so the project root is 3 levels up.
PROJECT_ROOT = Path(__file__).resolve().parents[2]

DATA_DIR = PROJECT_ROOT / "data"
RAW_DIR = DATA_DIR / "raw"              # downloaded ZIPs and extracted files
PROCESSED_DIR = DATA_DIR / "processed"  # cleaned outputs and the database
DB_PATH = PROCESSED_DIR / "distress.duckdb"

# Read key=value pairs from .env into environment variables (if the file exists).
# On GitHub Actions there is no .env; the same variable comes from Secrets instead.
load_dotenv(PROJECT_ROOT / ".env")


def get_api_key() -> str:
    """Return the Companies House API key, or fail with a clear message."""
    key = os.getenv("COMPANIES_HOUSE_API_KEY")
    if not key:
        raise RuntimeError(
            "COMPANIES_HOUSE_API_KEY is not set. "
            "Copy .env.example to .env and add your key."
        )
    return key
