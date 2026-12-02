"""Step 2 tests: saving parsed rows to DuckDB and parsing a whole ZIP."""

import zipfile
from datetime import date
from pathlib import Path

from distress_radar.db import get_connection, save_accounts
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
