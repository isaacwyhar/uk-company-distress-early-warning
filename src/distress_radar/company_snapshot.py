"""Load Companies House's free monthly company snapshot (week 7).

The API answers one company at a time (600 requests per 5 minutes), so the
daily job only looks up the 500 riskiest companies. But three of the seven
warning signs need just a few facts per company:

    status                         -> insolvency status (liquidation, ...)
    accounts next due date         -> accounts overdue
    confirmation statement due     -> confirmation statement overdue

Companies House publishes those facts for EVERY company still on the
register in one free download, the "Free Company Data Product":
    https://download.companieshouse.gov.uk/en_output.html
It is a set of ZIPs (BasicCompanyData-2026-12-12-part1_7.zip ... part7_7),
each holding one CSV, about 510 MB in total. The page says it is refreshed
monthly, but in December 2026 a new file appeared every day (12 and 13 Dec),
so the job simply loads whichever snapshot is newest.

When the page lists a snapshot newer than the one in the database, this job
downloads the parts one at a time, copies the columns we need into a clean
temporary CSV, deletes each ZIP, and finally lets DuckDB turn that CSV into
the table company_snapshot (only the latest snapshot is kept). Like a
monthly bank statement next to the daily cash book: less fresh than looking
each item up, but it covers everything at once.

Run it with:
    python -m distress_radar.company_snapshot
"""

import argparse
import csv
import io
import re
import tempfile
import zipfile
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import requests

from distress_radar.accounts_download import BASE_URL, download_file
from distress_radar.config import DB_PATH, RAW_DIR
from distress_radar.db import create_snapshot_table, get_connection

INDEX_URL = BASE_URL + "en_output.html"

# BasicCompanyData-2026-12-12-part3_7.zip -> date 2026-12-12, part 3 of 7.
PART_PATTERN = re.compile(r"BasicCompanyData-(\d{4}-\d{2}-\d{2})-part(\d+)_(\d+)\.zip")

# The columns we keep: {name in the snapshot's CSV header: our name}.
# Some header names start with a space (" ConfStmtNextDueDate"); headers
# are stripped before matching. Names are not kept: they come from the
# accounts and the API, and 5.7 million names would make the database big.
COLUMNS = {
    "CompanyNumber": "company_number",
    "Accounts.NextDueDate": "accounts_next_due",
    "Accounts.LastMadeUpDate": "last_accounts_made_up_to",
    "Accounts.AccountCategory": "accounts_category",
    "ConfStmtNextDueDate": "confirmation_statement_next_due",
    "Mortgages.NumMortOutstanding": "charges_outstanding",
    "IncorporationDate": "incorporation_date",
    "SICCode.SicText_1": "sic_code",
}

# The snapshot writes statuses in words ("In Administration"); the API, and
# so our early-warning rules, use codes ("administration"). This maps the
# words onto the API's codes, so both sources mean the same thing.
# {snapshot wording, lower case: (status code, status detail)}
STATUS_CODES = {
    "active": ("active", None),
    "active - proposal to strike off": ("active", "active-proposal-to-strike-off"),
    "liquidation": ("liquidation", None),
    "in administration": ("administration", None),
    "administration order": ("administration", None),
    "in administration/administrative receiver": ("administration", None),
    "in administration/receiver manager": ("administration", None),
    "receivership": ("receivership", None),
    "administrative receiver": ("receivership", None),
    "receiver manager / administrative receiver": ("receivership", None),
    # A receiver has been appointed over at least one charged asset: a formal
    # insolvency step, so it counts as receivership.
    "live but receiver manager on at least one charge": ("receivership", None),
    "voluntary arrangement": ("voluntary-arrangement", None),
    "voluntary arrangement / administrative receiver": ("voluntary-arrangement", None),
    "voluntary arrangement / receiver manager": ("voluntary-arrangement", None),
    "insolvency proceedings": ("insolvency-proceedings", None),
    "dissolved": ("dissolved", None),
}

# The clean CSV: our columns, then the status turned into API codes.
CLEAN_COLUMNS = list(COLUMNS.values()) + ["company_status", "company_status_detail"]


def find_snapshot(index_html: str) -> tuple[date, list[str]] | None:
    """The newest snapshot whose parts are ALL listed: (date, [file names]).

    Returns None when no snapshot is complete (e.g. the page is half-way
    through an update), so half a snapshot is never loaded.
    """
    parts: dict[date, dict[int, str]] = {}
    totals: dict[date, int] = {}
    for match in PART_PATTERN.finditer(index_html):
        day = date.fromisoformat(match.group(1))
        parts.setdefault(day, {})[int(match.group(2))] = match.group(0)
        totals[day] = int(match.group(3))
    complete = [day for day in parts if len(parts[day]) == totals[day]]
    if not complete:
        return None
    newest = max(complete)
    return newest, [parts[newest][n] for n in sorted(parts[newest])]


def status_code(text: str | None) -> tuple[str | None, str | None]:
    """'In Administration' -> ('administration', None).

    A wording not in STATUS_CODES is kept, in lower case, so nothing is lost.
    """
    if not text or not text.strip():
        return None, None
    wording = text.strip().lower()
    return STATUS_CODES.get(wording, (wording, None))


def _whole_rows(reader, width: int) -> Iterator[list[str]]:
    """CSV rows, re-joining the rare record that a stray line break splits.

    Every record should have as many fields as the header. In the 12 Dec
    2026 snapshot one record (a company with a very long name history) was
    split over two lines. The break fell inside a field, so gluing the last
    field of the first piece to the first field of the second piece gives
    the record back with the right number of fields. A row that still does
    not fit (e.g. a blank line) is skipped.
    """
    for row in reader:
        while 0 < len(row) < width:
            more = next(reader, None)
            if more is None:
                break
            row = row[:-1] + [row[-1] + (more[0] if more else "")] + more[1:]
        if len(row) == width:
            yield row


def clean_rows(zip_path: Path) -> Iterator[list[str]]:
    """The columns we keep from one snapshot ZIP, in CLEAN_COLUMNS order.

    Dates stay as text here (dd/mm/yyyy); DuckDB converts them all at once,
    which is far faster than converting 5.7 million rows in Python.
    """
    with zipfile.ZipFile(zip_path) as zf:
        member = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
        with zf.open(member) as raw:
            reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8",
                                                 errors="replace", newline=""))
            header = [name.strip() for name in next(reader)]
            positions = [header.index(name) for name in COLUMNS]
            status_at = header.index("CompanyStatus")
            for row in _whole_rows(reader, len(header)):
                code, detail = status_code(row[status_at])
                yield [row[i].strip() for i in positions] + [code or "", detail or ""]


# Turn the clean CSV into the table, replacing the previous snapshot.
# TRY_STRPTIME gives NULL for an empty or malformed date instead of failing;
# NULLIF(x, '') turns empty text into NULL. SIC codes are written like
# "62020 - Information technology consultancy activities": keep the number.
REPLACE_ROWS_SQL = """
INSERT INTO company_snapshot BY NAME   -- match columns by name, not position
SELECT
    CAST(? AS DATE)                                                  AS snapshot_date,
    company_number,
    NULLIF(company_status, '')                                       AS company_status,
    NULLIF(company_status_detail, '')                                AS company_status_detail,
    TRY_STRPTIME(accounts_next_due, '%d/%m/%Y')::DATE                AS accounts_next_due,
    TRY_STRPTIME(last_accounts_made_up_to, '%d/%m/%Y')::DATE         AS last_accounts_made_up_to,
    NULLIF(accounts_category, '')                                    AS accounts_category,
    TRY_STRPTIME(confirmation_statement_next_due, '%d/%m/%Y')::DATE  AS confirmation_statement_next_due,
    TRY_CAST(charges_outstanding AS INTEGER)                         AS charges_outstanding,
    TRY_STRPTIME(incorporation_date, '%d/%m/%Y')::DATE               AS incorporation_date,
    NULLIF(split_part(sic_code, ' - ', 1), '')                       AS sic_code
FROM read_csv(?, header = true, all_varchar = true)
WHERE company_number <> ''
-- One row per company (a number listed twice keeps one row).
QUALIFY ROW_NUMBER() OVER (PARTITION BY company_number) = 1
"""


def build_table(con, snapshot_date: date, clean_csv: Path) -> int:
    """Replace the rows of company_snapshot with the clean CSV's rows.

    Delete and insert happen in one transaction: if the insert fails, the
    previous snapshot is kept rather than left half-replaced.
    """
    create_snapshot_table(con)
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute("DELETE FROM company_snapshot")
        con.execute(REPLACE_ROWS_SQL, [snapshot_date, str(clean_csv)])
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return con.execute("SELECT count(*) FROM company_snapshot").fetchall()[0][0]


def loaded_snapshot_date(con) -> date | None:
    """Date of the snapshot in the database, or None if none was loaded yet."""
    create_snapshot_table(con)
    return con.execute("SELECT max(snapshot_date) FROM company_snapshot").fetchall()[0][0]


def load_snapshot(con, snapshot_date: date, file_names: list[str],
                  raw_dir: Path = RAW_DIR / "snapshot", keep_zips: bool = False) -> int:
    """Download every part, copy the columns we need, build the table."""
    with tempfile.TemporaryDirectory() as tmp:
        clean_csv = Path(tmp) / "company_snapshot.csv"
        with open(clean_csv, "w", encoding="utf-8", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(CLEAN_COLUMNS)
            for name in file_names:
                zip_path = raw_dir / name
                was_there = zip_path.exists()
                download_file(BASE_URL + name, zip_path)
                rows = 0
                for row in clean_rows(zip_path):
                    writer.writerow(row)
                    rows += 1
                print(f"  {name}: {rows:,} companies")
                if not was_there and not keep_zips:
                    zip_path.unlink()  # ~73 MB each; the clean copy is all we need
        return build_table(con, snapshot_date, clean_csv)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=DB_PATH, help="database file")
    parser.add_argument("--keep-zips", action="store_true",
                        help="keep the downloaded ZIPs (default: delete them)")
    args = parser.parse_args()

    response = requests.get(INDEX_URL, timeout=60)
    response.raise_for_status()
    found = find_snapshot(response.text)
    if found is None:
        print("No complete company snapshot is listed on the Companies House page.")
        return
    snapshot_date, file_names = found

    con = get_connection(args.db)
    try:
        loaded = loaded_snapshot_date(con)
        if loaded is not None and loaded >= snapshot_date:
            print(f"Company snapshot of {loaded} is already loaded; nothing to do.")
            return
        print(f"Loading the company snapshot of {snapshot_date} ({len(file_names)} parts)...")
        count = load_snapshot(con, snapshot_date, file_names, keep_zips=args.keep_zips)
        print(f"Saved {count:,} companies from the snapshot of {snapshot_date}.")
    finally:
        con.close()


if __name__ == "__main__":
    main()
