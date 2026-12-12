"""Fill in company names for accounts saved before the parser read them.

Until week 6 the parser only read the figures, so older rows in
accounts_balance_sheet have no company_name. The name is in the original
files, so this job downloads each older daily ZIP again, reads ONLY the
name from every file and writes it into the empty rows.

- A day is filled once: as soon as any of its rows has a name, the day is
  skipped, so the daily workflow can run this every day at almost no cost.
- Companies House only lists the last few days of ZIPs. Older days cannot
  be downloaded any more; they are reported and left empty.
- A name that is already there is never overwritten.

Run it with:
    python -m distress_radar.backfill_names
"""

import argparse
import zipfile
from datetime import date
from pathlib import Path

import requests

from distress_radar.accounts_download import (BASE_URL, INDEX_URL, download_file,
                                              find_daily_files)
from distress_radar.config import DB_PATH, RAW_DIR
from distress_radar.db import create_accounts_table, get_connection
from distress_radar.ixbrl_parser import read_company_name


def days_without_names(con) -> list[date]:
    """Days (bulk_date) whose rows have no company name at all, oldest first."""
    create_accounts_table(con)  # makes sure the company_name column exists
    return [day for (day,) in con.execute("""
        SELECT bulk_date
        FROM accounts_balance_sheet
        WHERE bulk_date IS NOT NULL
        GROUP BY bulk_date
        HAVING count(company_name) = 0   -- count() skips NULLs: 0 = no names yet
        ORDER BY bulk_date
    """).fetchall()]


def names_in_zip(zip_path: Path) -> dict[str, str]:
    """{file name inside the ZIP: company name} for every file that has a name."""
    names = {}
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.namelist():
            if not member.lower().endswith((".html", ".xhtml")):
                continue  # same rule as the ingest: nested ZIPs are skipped
            try:
                name = read_company_name(zf.read(member))
            except Exception as exc:  # one bad file must not stop the day
                print(f"  ! could not read {member}: {exc}")
                continue
            if name:
                names[member] = name
    return names


def fill_names(con, names: dict[str, str]) -> int:
    """Write names into rows that have none. Returns how many rows were filled.

    The names go into a temporary table first, then ONE UPDATE joins it to
    the accounts on source_file, like a VLOOKUP filled down a whole column
    at once instead of typing each cell.
    """
    if not names:
        return 0
    con.execute("CREATE OR REPLACE TEMP TABLE backfill_names "
                "(source_file VARCHAR, company_name VARCHAR)")
    con.executemany("INSERT INTO backfill_names VALUES (?, ?)", list(names.items()))
    filled = con.execute("""
        UPDATE accounts_balance_sheet AS a
        SET company_name = n.company_name
        FROM backfill_names AS n
        WHERE a.source_file = n.source_file
          AND a.company_name IS NULL      -- never overwrite a name we already have
    """).fetchall()[0][0]
    con.execute("DROP TABLE backfill_names")
    return filled


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=DB_PATH, help="database file (default: the project database)")
    args = parser.parse_args()

    con = get_connection(args.db)
    days = days_without_names(con)
    if not days:
        print("Every day already has company names. Nothing to do.")
        return

    listed = find_daily_files(requests.get(INDEX_URL, timeout=60).text)
    total = 0
    for day in days:
        if day not in listed:
            print(f"{day}: no longer on the Companies House site, left without names.")
            continue
        zip_path = RAW_DIR / listed[day]
        already_here = zip_path.exists()
        download_file(BASE_URL + listed[day], zip_path)
        print(f"{day}: reading names from {zip_path.name} ...")
        filled = fill_names(con, names_in_zip(zip_path))
        total += filled
        print(f"{day}: filled {filled} names.")
        if not already_here:
            zip_path.unlink()  # we only needed it for the names; free the disk space
    con.close()
    print(f"Done. Filled {total} names in total.")


if __name__ == "__main__":
    main()
