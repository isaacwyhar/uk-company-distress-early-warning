"""Week 5, step 1 tests: the Parquet files for Power BI."""

from datetime import date, datetime
from pathlib import Path

import duckdb
import pytest

from distress_radar.dashboard import FLAG_COLUMNS
from distress_radar.db import get_connection, save_accounts
from distress_radar.powerbi_export import TABLES, export
from distress_radar.ratios import create_views

BASE = {"bulk_date": date(2026, 12, 2), "period_end": date(2026, 3, 31)}
ACCOUNTS = [
    # current ratio 0.5, turned net liabilities, net liabilities, + accounts overdue -> high
    {**BASE, "source_file": "1.html", "company_number": "00000001", "current_assets": 50,
     "creditors_within_one_year": 100, "net_assets": -40.25, "net_assets_prior": 10},
    # healthy, no company record looked up -> none
    {**BASE, "source_file": "2.html", "company_number": "00000002", "current_assets": 300,
     "creditors_within_one_year": 100, "net_assets": 100, "net_assets_prior": 90},
]


@pytest.fixture
def con():
    con = get_connection(":memory:")
    save_accounts(con, ACCOUNTS)
    create_views(con)
    con.execute(
        "INSERT INTO company_profile (company_number, snapshot_date, company_name, company_status, "
        "accounts_overdue, confirmation_statement_overdue, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ["00000001", date(2026, 12, 2), "Struggling Ltd", "active", True, False, datetime(2026, 12, 2)],
    )
    for number, day, level in [("00000001", date(2026, 12, 9), "high"),
                               ("00000002", date(2026, 12, 9), "none")]:
        con.execute("INSERT INTO early_warning_history (company_number, snapshot_date, risk_level) "
                    "VALUES (?, ?, ?)", [number, day, level])
    return con


def read(folder: Path, table: str) -> list[dict]:
    rel = duckdb.sql(f"SELECT * FROM '{folder / (table + '.parquet')}'")
    return [dict(zip(rel.columns, row)) for row in rel.fetchall()]


def test_writes_one_file_per_table_with_matching_counts(con, tmp_path):
    counts = export(con, tmp_path)
    assert set(counts) == set(TABLES)
    for table, n in counts.items():
        assert len(read(tmp_path, table)) == n
    assert counts["companies"] == 2
    assert counts["accounts"] == 2
    assert counts["risk_levels"] == 4


def test_companies_keep_types_and_link_to_companies_house(con, tmp_path):
    export(con, tmp_path)
    rows = {r["company_number"]: r for r in read(tmp_path, "companies")}
    first = rows["00000001"]
    assert first["company_name"] == "Struggling Ltd"
    assert first["risk_level"] == "high"
    # Points (the score that sets the level) and the plain count of signs fired.
    assert first["risk_points"] == 5
    assert first["red_flag_count"] == 3
    assert first["latest_period_end"] == date(2026, 3, 31)  # a real date, not text
    assert str(first["net_assets"]) == "-40.25"  # exact pence
    assert first["companies_house_url"].endswith("/company/00000001")
    assert rows["00000002"]["risk_level"] == "none"
    assert rows["00000002"]["risk_points"] == 0
    assert rows["00000002"]["has_profile"] is False


def test_warning_signs_have_one_row_per_company_and_sign(con, tmp_path):
    export(con, tmp_path)
    rows = read(tmp_path, "warning_signs")
    assert len(rows) == 2 * len(FLAG_COLUMNS)
    first = {r["warning_sign"]: r["result"] for r in rows if r["company_number"] == "00000001"}
    assert first["Current ratio below 1"] == "Yes"
    assert first["Accounts overdue"] == "Yes"
    assert first["Net assets halved"] == "No"  # it went negative; "halved" is for positive figures
    second = {r["warning_sign"]: r["result"] for r in rows if r["company_number"] == "00000002"}
    # No company record for 00000002: those signs are unknown, not "No".
    assert second["Accounts overdue"] == "Unknown"
    assert second["Current ratio below 1"] == "No"
    # Every risk_level in the data exists in the lookup table (for the Power BI relationship).
    levels = {r["risk_level"] for r in read(tmp_path, "risk_levels")}
    assert {r["risk_level"] for r in read(tmp_path, "companies")} <= levels


def test_daily_levels_are_one_row_per_day_and_level(con, tmp_path):
    export(con, tmp_path)
    rows = read(tmp_path, "daily_levels")
    assert {(r["day"], r["risk_level"]): r["companies"] for r in rows} == {
        (date(2026, 12, 9), "high"): 1,
        (date(2026, 12, 9), "medium"): 0,
        (date(2026, 12, 9), "low"): 0,
        (date(2026, 12, 9), "none"): 1,
    }
    # Parts for a two-line date axis: day number over "Dec 2026".
    assert {(r["day_of_month"], r["month"], r["month_label"]) for r in rows} == {
        (9, date(2026, 12, 1), "Dec 2026")
    }


def test_refresh_info_says_which_data_was_exported(con, tmp_path):
    export(con, tmp_path)
    [info] = read(tmp_path, "refresh_info")
    assert info["latest_file_date"] == date(2026, 12, 2)
    assert info["daily_files"] == 1
    assert info["accounts"] == 2


def test_export_folder_is_not_committed():
    gitignore = (Path(__file__).parents[1] / ".gitignore").read_text().splitlines()
    assert "powerbi/data/" in gitignore
