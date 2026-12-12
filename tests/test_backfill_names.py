"""Week 6 tests: filling in company names for accounts saved before week 6."""

import zipfile
from datetime import date
from pathlib import Path

from distress_radar.backfill_names import days_without_names, fill_names, names_in_zip
from distress_radar.db import get_connection, save_accounts

FIXTURE = Path(__file__).parent / "fixtures" / "sample_accounts.html"
OLD_DAY, NEW_DAY = date(2026, 12, 2), date(2026, 12, 12)


def make_db():
    con = get_connection(":memory:")
    save_accounts(con, [
        # Saved by an older version: no names.
        {"source_file": "a.html", "company_number": "00000001", "bulk_date": OLD_DAY},
        {"source_file": "b.html", "company_number": "00000002", "bulk_date": OLD_DAY},
        # Saved by today's version: has a name.
        {"source_file": "c.html", "company_number": "00000003", "bulk_date": NEW_DAY,
         "company_name": "TODAY LTD"},
    ])
    return con


def test_only_days_without_any_name_are_listed():
    assert days_without_names(make_db()) == [OLD_DAY]


def test_names_are_read_from_the_zip(tmp_path):
    zip_path = tmp_path / "Accounts_Bulk_Data-2026-12-02.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.write(FIXTURE, "Prod223_4346_01234567_20260331.html")
        zf.writestr("Prod223_4346_99999999_20260331_CIC.zip", b"nested zip, skipped")
    assert names_in_zip(zip_path) == {"Prod223_4346_01234567_20260331.html": "TEST TRADING LIMITED"}


def test_fill_names_only_fills_empty_rows():
    con = make_db()
    filled = fill_names(con, {"a.html": "A LTD", "c.html": "SHOULD NOT REPLACE",
                              "unknown.html": "NOT IN THE DATABASE"})
    assert filled == 1
    rows = con.execute("SELECT source_file, company_name FROM accounts_balance_sheet "
                       "ORDER BY source_file").fetchall()
    assert rows == [("a.html", "A LTD"), ("b.html", None), ("c.html", "TODAY LTD")]
    # The old day now has a name, so it is not downloaded again tomorrow.
    assert days_without_names(con) == []


def test_fill_names_with_nothing_to_fill():
    assert fill_names(make_db(), {}) == 0
