"""Keep the database safe in a GitHub Release (durable storage).

The Actions cache is deleted after 7 days without use, so on its own it is
not a safe home for months of collected data. A GitHub Release is a place on
GitHub where files can be attached and kept for good, free of charge.

Every daily run (on main) uploads a compressed, dated copy:
    distress-2026-12-09.duckdb.gz
and keeps the newest 7, like keeping last week's backup tapes.
If a run starts without the cache, it restores the newest copy instead.

Run it with (needs the GitHub CLI `gh`, already installed on GitHub's runners):
    python -m distress_radar.backup upload
    python -m distress_radar.backup restore
    python -m distress_radar.backup list
"""

import argparse
import gzip
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import date
from pathlib import Path

from distress_radar.config import DB_PATH

# Can be changed for a trial run, e.g. BACKUP_TAG=db-backup-test
RELEASE_TAG = os.environ.get("BACKUP_TAG", "db-backup")
KEEP = 7  # how many daily copies to keep
_NAME = re.compile(r"^distress-(\d{4}-\d{2}-\d{2})\.duckdb\.gz$")


# ---------- small rules, easy to test ----------

def backup_name(day: date) -> str:
    return f"distress-{day.isoformat()}.duckdb.gz"


def backup_names(asset_names: list[str]) -> list[str]:
    """Only our backup files, newest first (ISO dates sort like text)."""
    return sorted((n for n in asset_names if _NAME.match(n)), reverse=True)


def names_to_delete(asset_names: list[str], keep: int = KEEP) -> list[str]:
    """Everything older than the newest `keep` backups."""
    return backup_names(asset_names)[keep:]


def compress(src: Path, dest: Path) -> None:
    with open(src, "rb") as f_in, gzip.open(dest, "wb") as f_out:
        shutil.copyfileobj(f_in, f_out)


def decompress(src: Path, dest: Path) -> None:
    with gzip.open(src, "rb") as f_in, open(dest, "wb") as f_out:
        shutil.copyfileobj(f_in, f_out)


def row_count(db_path: Path) -> int:
    """Rows in the accounts table, 0 if the database or table is missing."""
    import duckdb

    if not Path(db_path).exists():
        return 0
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        return con.execute("SELECT count(*) FROM accounts_balance_sheet").fetchone()[0]
    except duckdb.CatalogException:
        return 0
    finally:
        con.close()


# ---------- talking to GitHub (through the gh command) ----------

def gh(*args: str) -> str:
    """Run a `gh` command and return what it prints; stop on any error."""
    result = subprocess.run(["gh", *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def list_assets() -> list[str]:
    """File names attached to the backup release ([] if it does not exist yet)."""
    try:
        data = json.loads(gh("release", "view", RELEASE_TAG, "--json", "assets"))
    except RuntimeError as error:
        if "not found" in str(error).lower():
            return []
        raise
    return [asset["name"] for asset in data["assets"]]


def ensure_release() -> None:
    try:
        gh("release", "view", RELEASE_TAG, "--json", "tagName")
    except RuntimeError:
        gh("release", "create", RELEASE_TAG, "--title", "Database backups",
           "--notes", "Daily compressed copies of the DuckDB database (newest 7 kept).",
           "--latest=false")


def upload(db_path: Path = DB_PATH, day: date | None = None) -> str:
    rows = row_count(db_path)
    if rows == 0:
        # Never replace good backups with an empty database.
        raise SystemExit("Refusing to back up: the database has no accounts rows.")
    ensure_release()
    name = backup_name(day or date.today())
    with tempfile.TemporaryDirectory() as tmp:
        gz = Path(tmp) / name
        compress(db_path, gz)
        size_mb = gz.stat().st_size / 1e6
        # --clobber: a second run on the same day replaces that day's copy.
        gh("release", "upload", RELEASE_TAG, str(gz), "--clobber")
    # Delete old copies only after the new one is safely uploaded.
    for old in names_to_delete(list_assets()):
        gh("release", "delete-asset", RELEASE_TAG, old, "--yes")
    print(f"Backed up {rows:,} rows as {name} ({size_mb:.1f} MB).")
    return name


def restore(db_path: Path = DB_PATH) -> str | None:
    """Download the newest backup to `db_path`. Returns its name, or None if none exist."""
    names = backup_names(list_assets())
    if not names:
        print("No backups yet: starting with an empty database.")
        return None
    newest = names[0]
    with tempfile.TemporaryDirectory() as tmp:
        gh("release", "download", RELEASE_TAG, "--pattern", newest, "--dir", tmp)
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        decompress(Path(tmp) / newest, Path(db_path))
    print(f"Restored {newest}: {row_count(db_path):,} rows.")
    return newest


def main() -> None:
    parser = argparse.ArgumentParser(description="Back up / restore the database via a GitHub Release.")
    parser.add_argument("action", choices=["upload", "restore", "list"])
    args = parser.parse_args()
    if args.action == "upload":
        upload()
    elif args.action == "restore":
        restore()
    else:
        for name in backup_names(list_assets()):
            print(name)


if __name__ == "__main__":
    main()
