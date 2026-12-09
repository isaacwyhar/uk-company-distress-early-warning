"""Step 2 tests: saving parsed rows to DuckDB and parsing a whole ZIP."""

import zipfile
from datetime import date
from pathlib import Path

from distress_radar.db import get_connection, repair_company_numbers, save_accounts
from distress_radar.ingest_accounts import parse_zip

FIXTURE = Path(__file__).parent / "fixtures" / "sample_accounts.html"


def test_rerun_replaces_instead_of_duplicating():
    con = get_connection(":memory:")
    row = {"source_file": "a.html", "company_number": "01234567", "cash": 100}
    save_accounts(con, [row])
    save_accounts(con, [{**row, "cash": 200}])  # same file loaded again, new value

    rows = con.execute("SELECT company_number, cash FROM accounts_balance_sheet").fetchall()
    assert len(rows) == 1
    assert rows[0][1] == 200


def test_parse_zip_end_to_end(tmp_path):
    # Build a small ZIP shaped like the real daily file.
    zip_path = tmp_path / "Accounts_Bulk_Data-2026-12-01.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.write(FIXTURE, "Prod223_4346_01234567_20260331.html")
        zf.writestr("Prod223_4346_99999999_20260331_CIC.zip", b"nested zip, skipped")

    rows, stats = parse_zip(zip_path, date(2026, 12, 1))

    assert stats["parsed"] == 1
    assert stats["skipped"] == 1
    assert rows[0]["source_file"] == "Prod223_4346_01234567_20260331.html"
    assert rows[0]["bulk_date"] == date(2026, 12, 1)


def test_repair_fixes_numbers_saved_by_the_week_1_parser():
    con = get_connection(":memory:")
    day = date(2026, 12, 2)
    save_accounts(con, [
        # Leading zeros lost, as the week 1 parser stored it.
        {"source_file": "Prod223_4363_00912163_20260331.html", "company_number": "912163", "bulk_date": day},
        # Website address instead of a number (software swapped the fields).
        {"source_file": "Prod223_4363_00590962_20260331.html",
         "company_number": "http://www.companieshouse.gov.uk/", "bulk_date": day},
        # Already correct: must not be touched.
        {"source_file": "Prod223_4363_SC702592_20260331.html", "company_number": "SC702592", "bulk_date": day},
    ])
    assert repair_company_numbers(con) == 2
    numbers = [r[0] for r in con.execute(
        "SELECT company_number FROM accounts_balance_sheet ORDER BY source_file").fetchall()]
    assert numbers == ["00590962", "00912163", "SC702592"]
    # Running it again changes nothing.
    assert repair_company_numbers(con) == 0
