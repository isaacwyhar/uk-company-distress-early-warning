"""Week 2, step 2 tests: combining ratios with company profiles."""

from datetime import date, datetime

import pytest

from distress_radar.company_profile import companies_to_fetch
from distress_radar.db import get_connection, save_accounts
from distress_radar.ratios import create_views

ACCOUNTS = [
    {"source_file": "a.html", "company_number": "00000001", "company_name": "OLD NAME LTD",
     "bulk_date": date(2026, 12, 1),
     "period_end": date(2026, 3, 31), "current_assets": 200, "creditors_within_one_year": 100,
     "net_assets": 100, "net_assets_prior": 90},
    {"source_file": "b.html", "company_number": "00000002", "company_name": "FROM ACCOUNTS LTD",
     "bulk_date": date(2026, 12, 1),
     "period_end": date(2026, 3, 31), "current_assets": 50, "creditors_within_one_year": 100,
     "net_assets": -40, "net_assets_prior": 10},            # turned negative: riskiest
    {"source_file": "c.html", "company_number": "00000003", "bulk_date": date(2026, 12, 1),
     "period_end": date(2026, 3, 31), "current_assets": 80, "creditors_within_one_year": 100,
     "net_assets": -5, "net_assets_prior": -1},             # negative both years
]


def add_profile(con, number, snapshot, status, accounts_overdue):
    con.execute(
        "INSERT INTO company_profile (company_number, snapshot_date, company_status, "
        "accounts_overdue, fetched_at) VALUES (?, ?, ?, ?, ?)",
        [number, snapshot, status, accounts_overdue, datetime.combine(snapshot, datetime.min.time())],
    )


@pytest.fixture
def con():
    con = get_connection(":memory:")
    save_accounts(con, ACCOUNTS)
    create_views(con)
    # Company 1: two snapshots; the newer one says liquidation.
    add_profile(con, "00000001", date(2026, 11, 30), "active", False)
    add_profile(con, "00000001", date(2026, 12, 2), "liquidation", True)
    return con


def test_left_join_keeps_companies_without_profile(con):
    rows = con.execute(
        "SELECT company_number, has_profile FROM v_company_risk ORDER BY company_number"
    ).fetchall()
    # All 3 companies stay; an INNER JOIN would have dropped 2 and 3.
    assert rows == [("00000001", True), ("00000002", False), ("00000003", False)]


def test_uses_latest_profile_snapshot(con):
    status, overdue, profile_date = con.execute(
        "SELECT company_status, accounts_overdue, profile_date FROM v_company_risk "
        "WHERE company_number = '00000001'"
    ).fetchone()
    assert (status, overdue, profile_date) == ("liquidation", True, date(2026, 12, 2))


def test_company_name_prefers_the_profile_then_the_accounts(con):
    # Company 1 changed its name: the profile (today's name) wins.
    con.execute("UPDATE company_profile SET company_name = 'NEW NAME LTD' "
                "WHERE company_number = '00000001'")
    rows = con.execute(
        "SELECT company_number, company_name FROM v_company_risk ORDER BY company_number"
    ).fetchall()
    assert rows == [
        ("00000001", "NEW NAME LTD"),       # profile name
        ("00000002", "FROM ACCOUNTS LTD"),  # not looked up yet: name from the accounts
        ("00000003", None),                 # no name anywhere
    ]


def test_one_row_per_company_even_with_profile_history(con):
    assert con.execute("SELECT count(*) FROM v_company_risk").fetchone()[0] == 3


TODAY = date(2026, 12, 3)


def test_missing_profiles_are_listed_riskiest_first(con):
    # 00000001's profile (2 Dec) is fresh; 00000002 turned negative this year.
    assert companies_to_fetch(con, limit=10, today=TODAY) == ["00000002", "00000003"]
    assert companies_to_fetch(con, limit=1, today=TODAY) == ["00000002"]


def test_old_profiles_are_refreshed(con):
    # 31 days later the 2 Dec snapshot is older than 30 days: look it up again.
    later = date(2027, 1, 2)
    assert companies_to_fetch(con, limit=10, today=later) == ["00000002", "00000003", "00000001"]
    # A shorter limit on age makes it stale sooner.
    assert "00000001" in companies_to_fetch(con, limit=10, max_age_days=0, today=TODAY)
