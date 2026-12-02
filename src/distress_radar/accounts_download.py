"""Find and download the latest daily Accounts Data Product ZIP.

Companies House publishes one ZIP per working day on this page:
    https://download.companieshouse.gov.uk/en_accountsdata.html
Each link looks like:  Accounts_Bulk_Data-2026-12-01.zip
"""

import re
from datetime import date
from pathlib import Path

import requests

from distress_radar.config import RAW_DIR

BASE_URL = "https://download.companieshouse.gov.uk/"
INDEX_URL = BASE_URL + "en_accountsdata.html"

# Regex = a text pattern. This one matches the daily file names and
# "captures" the date part (the bit inside the brackets) so we can read it.
DAILY_FILE_PATTERN = re.compile(r"Accounts_Bulk_Data-(\d{4}-\d{2}-\d{2})\.zip")


def find_daily_files(index_html: str) -> dict[date, str]:
    """Return {file date: file name} for every daily ZIP linked on the page."""
    files = {}
    for match in DAILY_FILE_PATTERN.finditer(index_html):
        file_name = match.group(0)                     # whole match: the file name
        file_date = date.fromisoformat(match.group(1))  # captured part: "2026-12-01"
        files[file_date] = file_name
    return files


def latest_daily_file(index_html: str) -> tuple[date, str]:
    """Pick the most recent daily ZIP listed on the page."""
    files = find_daily_files(index_html)
    if not files:
        raise RuntimeError("No daily accounts ZIP found on the Companies House page.")
    newest = max(files)  # dates compare like numbers, so max() = most recent
    return newest, files[newest]


def download_file(url: str, dest: Path) -> Path:
    """Download `url` to `dest`, skipping the download if the file already exists.

    Writes to a temporary ".part" file first and renames at the end, so a
    broken download never leaves a half-finished ZIP that looks complete.
    """
    if dest.exists():
        print(f"Already downloaded: {dest.name}")
        return dest

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")

    # stream=True: read the file in chunks instead of loading 300+ MB into memory.
    with requests.get(url, stream=True, timeout=60) as response:
        response.raise_for_status()  # stop with an error on 404, 500, etc.
        with open(tmp, "wb") as f:
            for chunk in response.iter_content(chunk_size=1024 * 1024):  # 1 MB
                f.write(chunk)

    tmp.replace(dest)
    print(f"Downloaded: {dest.name} ({dest.stat().st_size / 1e6:.1f} MB)")
    return dest


def download_latest(raw_dir: Path = RAW_DIR, file_date: date | None = None) -> tuple[date, Path]:
    """Download the latest daily ZIP (or the one for `file_date`) into raw_dir."""
    index_html = requests.get(INDEX_URL, timeout=60).text

    if file_date is None:
        file_date, file_name = latest_daily_file(index_html)
    else:
        files = find_daily_files(index_html)
        if file_date not in files:
            raise RuntimeError(f"No accounts ZIP listed for {file_date}.")
        file_name = files[file_date]

    path = download_file(BASE_URL + file_name, raw_dir / file_name)
    return file_date, path
