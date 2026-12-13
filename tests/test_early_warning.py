"""Week 2, step 3 tests: the rule-based early-warning score."""

from datetime import date, datetime

import pytest

from distress_radar.db import get_connection, save_accounts
from distress_radar.ratios import create_views

BASE = {"bulk_date": date(2026, 12, 1), "period_end": date(2026, 3, 31)}

ACCOUNTS = [
    # Healthy, and profile fetched and clean -> 0 flags, all 8 checked.
    {**BASE, "source_file": "1.html", "company_number": "00000001", "current_assets": 200,
     "creditors_within_one_year": 100, "net_assets": 100, "net_assets_prior": 90},
    # Turned negative + current ratio 0.5 + statement overdue.
    {**BASE, "source_file": "2.html", "company_number": "00000002", "current_assets": 50,
     "creditors_within_one_year": 100, "net_assets": -40, "net_assets_prior": 10},
    # Long-term net liabilities only, no profile fetched -> 1 flag, 4 checked.
    {**BASE, "source_file": "3.html", "company_number": "00000003", "current_assets": 120,
     "creditors_within_one_year": 100, "net_assets": -5, "net_assets_prior": -5},
    # Healthy figures but in liquidation -> always "high".
    {**BASE, "source_file": "4.html", "company_number": "00000004", "current_assets": 200,
     "creditors_within_one_year": 100, "net_assets": 100, "net_assets_prior": 100},
    # Still positive but fell from 100 to 30 -> "net assets halved" only.
    {**BASE, "source_file": "5.html", "company_number": "00000005", "current_assets": 200,
     "creditors_within_one_year": 100, "net_assets": 30, "net_assets_prior": 100},
]

PROFILES = [
    # (number, status, accounts overdue, confirmation statement overdue)
    ("00000001", "active", False, False),
    ("00000002", "active", False, True),
    ("00000004", "liquidation", False, False),
]


@pytest.fixture
def con():
    con = get_connection(":memory:")
    save_accounts(con, ACCOUNTS)
    create_views(con)
    for number, status, acc_od, cs_od in PROFILES:
        con.execute(
            "INSERT INTO company_profile (company_number, snapshot_date, company_status, "
            "accounts_overdue, confirmation_statement_overdue, fetched_at) VALUES (?, ?, ?, ?, ?, ?)",
            [number, date(2026, 12, 2), status, acc_od, cs_od, datetime(2026, 12, 2)],
        )
    return con


def score(con, number):
    return con.execute(
        "SELECT red_flag_count, flags_known, flags_triggered, risk_level "
        "FROM v_early_warning WHERE company_number = ?", [number]
    ).fetchone()


def test_healthy_company_scores_zero(con):
    assert score(con, "00000001") == (0, 8, "", "none")


def test_several_warnings_add_up(con):
    count, known, triggered, level = score(con, "00000002")
    assert count == 3
    assert known == 8
    assert triggered == "turned net liabilities, current ratio < 1, confirmation statement overdue"
    assert level == "high"


def test_turning_negative_counts_once_not_three_times(con):
    flags = con.execute(
        "SELECT flag_turned_net_liabilities, flag_net_liabilities, flag_net_assets_halved "
        "FROM v_early_warning WHERE company_number = '00000002'"
    ).fetchone()
    assert flags == (True, False, False)


def test_positive_but_halved(con):
    count, _, triggered, level = score(con, "00000005")
    assert (count, triggered, level) == (1, "net assets halved", "low")


def test_unknown_flags_are_not_counted_but_coverage_shows_it(con):
    # No profile: the 4 company-record flags are unknown, not "fine".
    count, known, triggered, level = score(con, "00000003")
    assert (count, known) == (1, 4)
    assert triggered == "net liabilities"
    assert level == "low"


def test_insolvency_status_is_always_high(con):
    count, _, triggered, level = score(con, "00000004")
    assert count == 1
    assert triggered == "insolvency status"
    assert level == "high"


def test_proposal_to_strike_off_counts_as_a_sign(con):
    # Company 5 already has 1 flag (net assets halved). Companies House now
    # proposes to strike it off, and its confirmation statement is overdue:
    # both count (week 8 decision), so 3 flags -> high.
    con.execute(
        "INSERT INTO company_profile (company_number, snapshot_date, company_status, "
        "company_status_detail, accounts_overdue, confirmation_statement_overdue, fetched_at) "
        "VALUES ('00000005', ?, 'active', 'active-proposal-to-strike-off', FALSE, TRUE, ?)",
        [date(2026, 12, 2), datetime(2026, 12, 2)],
    )
    count, known, triggered, level = score(con, "00000005")
    assert (count, known, level) == (3, 8, "high")
    assert triggered == "net assets halved, confirmation statement overdue, proposal to strike off"


def test_strike_off_sign_is_unknown_without_a_company_record(con):
    flags = con.execute(
        "SELECT company_number, flag_strike_off_proposal FROM v_early_warning "
        "WHERE company_number IN ('00000001', '00000003') ORDER BY 1"
    ).fetchall()
    assert flags == [("00000001", False), ("00000003", None)]


def test_one_row_per_company(con):
    assert con.execute("SELECT count(*) FROM v_early_warning").fetchone()[0] == 5
