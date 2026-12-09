"""Daily job: download the latest accounts ZIP, parse every file, save to DuckDB.

Run it with:
    python -m distress_radar.ingest_accounts                 # latest day
    python -m distress_radar.ingest_accounts --limit 200     # quick test run
    python -m distress_radar.ingest_accounts --date 2026-11-07
"""

import argparse
import zipfile
from datetime import date
from pathlib import Path

from distress_radar.accounts_download import download_latest
from distress_radar.db import get_connection, repair_company_numbers, save_accounts
from distress_radar.ixbrl_parser import parse_ixbrl
from distress_radar.ratios import create_views


def parse_zip(zip_path: Path, bulk_date: date, limit: int | None = None) -> tuple[list[dict], dict]:
    """Parse every iXBRL file inside the ZIP.

    We read each file straight from the ZIP in memory instead of unpacking
    ~8,000 files (~500 MB) onto disk first: same result, faster, less clutter.
    """
    rows = []
    stats = {"files": 0, "parsed": 0, "no_data": 0, "errors": 0, "skipped": 0}

    with zipfile.ZipFile(zip_path) as zf:
        for name in zf.namelist():
            if limit is not None and stats["files"] >= limit:
                break
            if not name.lower().endswith((".html", ".xhtml")):
                # A few filings (e.g. community interest companies, "_CIC.zip")
                # come as a ZIP inside the ZIP. Skipped for now (~0.2% of files).
                stats["skipped"] += 1
                continue

            stats["files"] += 1
            try:
                row = parse_ixbrl(zf.read(name), source_name=name)
            except Exception as exc:  # one bad file must not stop the whole day
                stats["errors"] += 1
                print(f"  ! could not parse {name}: {exc}")
                continue

            if row is None:
                stats["no_data"] += 1  # e.g. dormant-company accounts with no figures we use
                continue
            row["source_file"] = name
            row["bulk_date"] = bulk_date
            rows.append(row)
            stats["parsed"] += 1

            if stats["files"] % 1000 == 0:
                print(f"  ...{stats['files']} files read")

    return rows, stats


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--date", type=date.fromisoformat, help="YYYY-MM-DD (default: latest)")
    parser.add_argument("--limit", type=int, help="only parse the first N files (for testing)")
    args = parser.parse_args()

    bulk_date, zip_path = download_latest(file_date=args.date)
    print(f"Parsing {zip_path.name} ...")
    rows, stats = parse_zip(zip_path, bulk_date, limit=args.limit)

    con = get_connection()
    saved = save_accounts(con, rows)
    repaired = repair_company_numbers(con)  # fixes rows saved by older versions
    if repaired:
        print(f"Repaired {repaired} company numbers saved by an older version.")
    create_views(con)  # keep the ratio views in the database up to date
    total = con.execute("SELECT count(*) FROM accounts_balance_sheet").fetchone()[0]
    con.close()

    print(f"Done. {stats}")
    print(f"Saved {saved} rows; table now has {total} rows.")


if __name__ == "__main__":  # only runs when started as a script, not when imported
    main()
