"""Week 3, step 3 tests: status changes and the warning-level history."""

from datetime import date, datetime

import duckdb
import pytest

from distress_radar.db import create_warning_history_table, get_connection, save_accounts
from distress_radar.ratios import create_views
from distress_radar.status_changes import record_warning_levels

DEC_2, JAN_5, FEB_5 = date(2026, 12, 2), date(2027, 1, 5), date(2027, 2, 5)

BASE = {"bulk_date": date(2026, 12, 1), "period_end": date(2026, 3, 31),
        "current_assets": 50, "creditors_within_one_year": 100}
ACCOUNTS = [
    # Weak figures: turned net liabilities + current ratio 0.5.
    {**BASE, "source_file": "a.html", "company_number": "0000000A", "net_assets": -40, "net_assets_prior": 10},
    {**BASE, "source_file": "b.html", "company_number": "0000000B", "net_assets": 100, "net_assets_prior": 100},
    {**BASE, "source_file": "c.html", "company_number": "0000000C", "net_assets": 100, "net_assets_prior": 100},
]


def add_profile(con, number, day, status="active", detail=None, insolvency_history=False):
    con.execute(
        "INSERT INTO company_profile (company_number, snapshot_date, company_name, company_status, "
        "company_status_detail, has_insolvency_history, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [number, day, f"Company {number}", status, detail, insolvency_history, datetime.combine(day, datetime.min.time())],
    )


@pytest.fixture
def con():
    con = get_connection(":memory:")
    save_accounts(con, ACCOUNTS)
    create_views(con)
    return con


def changes(con):
    return con.execute(
        "SELECT company_number, event_type, previous_status, new_status, detected_on, "
        "days_between_snapshots, risk_level_before, warning_date "
        "FROM v_status_changes ORDER BY company_number, detected_on"
    ).fetchall()


def test_no_change_and_single_snapshot_give_no_rows(con):
    add_profile(con, "0000000A", DEC_2)
    add_profile(con, "0000000B", DEC_2)
    add_profile(con, "0000000B", JAN_5)          # looked up twice, nothing changed
    assert changes(con) == []


def test_liquidation_is_found_with_the_warning_from_before(con):
    add_profile(con, "0000000A", DEC_2)
    record_warning_levels(con, DEC_2)            # A is "medium" (2 flags) on Dec 2
    add_profile(con, "0000000A", JAN_5, status="liquidation", insolvency_history=True)
    record_warning_levels(con, JAN_5)            # now "high": insolvency is itself a flag

    [row] = changes(con)
    number, event, old, new, detected, gap, level_before, warning_date = row
    assert (number, event, old, new) == ("0000000A", "insolvency", "active", "liquidation")
    assert detected == JAN_5 and gap == 34
    # The warning BEFORE the change, not the "high" recorded on the same day.
    assert (level_before, warning_date) == ("medium", DEC_2)


def test_strike_off_then_dissolved(con):
    add_profile(con, "0000000C", DEC_2)
    add_profile(con, "0000000C", JAN_5, detail="active-proposal-to-strike-off")
    add_profile(con, "0000000C", FEB_5, status="dissolved")
    events = [(row[1], row[4]) for row in changes(con)]
    assert events == [("strike_off_proposed", JAN_5), ("dissolved", FEB_5)]


def test_strike_off_withdrawn_is_back_to_normal(con):
    add_profile(con, "0000000C", DEC_2, detail="active-proposal-to-strike-off")
    add_profile(con, "0000000C", JAN_5)
    assert [row[1] for row in changes(con)] == ["back_to_normal"]


def test_no_warning_saved_yet_gives_null_not_an_error(con):
    add_profile(con, "0000000A", DEC_2)
    add_profile(con, "0000000A", JAN_5, status="administration")
    [row] = changes(con)
    assert row[1] == "insolvency" and row[6] is None


def test_history_saves_only_companies_whose_score_changed(con):
    assert record_warning_levels(con, DEC_2) == 3        # first day: everyone
    assert record_warning_levels(con, JAN_5) == 0        # nothing changed
    add_profile(con, "0000000B", FEB_5)                  # profile adds flags_known
    assert record_warning_levels(con, FEB_5) == 1


def test_recording_twice_on_one_day_does_not_duplicate(con):
    record_warning_levels(con, DEC_2)
    record_warning_levels(con, DEC_2)
    assert con.execute("SELECT count(*) FROM early_warning_history").fetchone()[0] == 3


def test_history_saves_the_points(con):
    record_warning_levels(con, DEC_2)
    # Company A: turned net liabilities (3) + current ratio below 1 (0).
    row = con.execute("SELECT risk_level, red_flag_count, risk_points FROM early_warning_history "
                      "WHERE company_number = '0000000A'").fetchone()
    assert row == ("medium", 2, 3)


def test_history_table_from_before_points_gets_the_new_column():
    # The database restored from the backup has the history table without
    # risk_points; opening it must add the column, empty for the old rows.
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE early_warning_history (company_number VARCHAR, snapshot_date DATE, "
                "risk_level VARCHAR, red_flag_count INTEGER, flags_known INTEGER, flags_triggered VARCHAR, "
                "PRIMARY KEY (company_number, snapshot_date))")
    con.execute("INSERT INTO early_warning_history VALUES ('0000000A', '2026-11-01', 'medium', 2, 4, 'x')")
    create_warning_history_table(con)
    assert con.execute("SELECT risk_level, risk_points FROM early_warning_history").fetchall() == [("medium", None)]
