"""Week 2, step 3 tests: the rule-based early-warning score.

Stage D changed the score from "count the signs" to "add up points per sign"
(points from the back-test); red_flag_count still counts the signs.
"""

from datetime import date, datetime

import pytest

from distress_radar.db import get_connection, save_accounts
from distress_radar.ratios import create_views

BASE = {"bulk_date": date(2026, 12, 1), "period_end": date(2026, 3, 31)}

ACCOUNTS = [
    # Healthy, and profile fetched and clean -> 0 flags, all 8 checked.
    {**BASE, "source_file": "1.html", "company_number": "00000001", "current_assets": 200,
     "creditors_within_one_year": 100, "net_assets": 100, "net_assets_prior": 90},
    # Turned negative (3) + current ratio 0.5 (0) + statement overdue (1) = 4 points.
    {**BASE, "source_file": "2.html", "company_number": "00000002", "current_assets": 50,
     "creditors_within_one_year": 100, "net_assets": -40, "net_assets_prior": 10},
    # Long-term net liabilities only (1 point), no profile fetched -> 4 checked.
    {**BASE, "source_file": "3.html", "company_number": "00000003", "current_assets": 120,
     "creditors_within_one_year": 100, "net_assets": -5, "net_assets_prior": -5},
    # Healthy figures but in liquidation -> always "high".
    {**BASE, "source_file": "4.html", "company_number": "00000004", "current_assets": 200,
     "creditors_within_one_year": 100, "net_assets": 100, "net_assets_prior": 100},
    # Still positive but fell from 100 to 30 -> "net assets halved" only (2 points).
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


def points(con, number):
    return con.execute(
        "SELECT risk_points FROM v_early_warning WHERE company_number = ?", [number]
    ).fetchone()[0]


def test_healthy_company_scores_zero(con):
    assert score(con, "00000001") == (0, 8, "", "none")
    assert points(con, "00000001") == 0


def test_several_warnings_add_up(con):
    count, known, triggered, level = score(con, "00000002")
    assert count == 3
    assert known == 8
    assert triggered == "turned net liabilities, current ratio < 1, confirmation statement overdue"
    assert points(con, "00000002") == 4      # 3 + 0 + 1
    assert level == "medium"                 # high starts at 5


def test_turning_negative_counts_once_not_three_times(con):
    flags = con.execute(
        "SELECT flag_turned_net_liabilities, flag_net_liabilities, flag_net_assets_halved "
        "FROM v_early_warning WHERE company_number = '00000002'"
    ).fetchone()
    assert flags == (True, False, False)


def test_positive_but_halved(con):
    count, _, triggered, level = score(con, "00000005")
    assert (count, triggered, level) == (1, "net assets halved", "medium")
    assert points(con, "00000005") == 2


def test_unknown_flags_are_not_counted_but_coverage_shows_it(con):
    # No profile: the 4 company-record flags are unknown, not "fine".
    count, known, triggered, level = score(con, "00000003")
    assert (count, known) == (1, 4)
    assert triggered == "net liabilities"
    assert points(con, "00000003") == 1
    assert level == "low"


def test_insolvency_status_is_always_high(con):
    count, _, triggered, level = score(con, "00000004")
    assert count == 1
    assert triggered == "insolvency status"
    assert points(con, "00000004") == 5
    assert level == "high"


def test_proposal_to_strike_off_counts_as_a_sign(con):
    # Company 5 already has net assets halved (2 points). Companies House now
    # proposes to strike it off, and its confirmation statement is overdue:
    # both count (week 8 decision), 1 point each, so 4 points -> medium.
    con.execute(
        "INSERT INTO company_profile (company_number, snapshot_date, company_status, "
        "company_status_detail, accounts_overdue, confirmation_statement_overdue, fetched_at) "
        "VALUES ('00000005', ?, 'active', 'active-proposal-to-strike-off', FALSE, TRUE, ?)",
        [date(2026, 12, 2), datetime(2026, 12, 2)],
    )
    count, known, triggered, level = score(con, "00000005")
    assert (count, known, level) == (3, 8, "medium")
    assert points(con, "00000005") == 4
    assert triggered == "net assets halved, confirmation statement overdue, proposal to strike off"


def test_strike_off_sign_is_unknown_without_a_company_record(con):
    flags = con.execute(
        "SELECT company_number, flag_strike_off_proposal FROM v_early_warning "
        "WHERE company_number IN ('00000001', '00000003') ORDER BY 1"
    ).fetchall()
    assert flags == [("00000001", False), ("00000003", None)]


def test_one_row_per_company(con):
    assert con.execute("SELECT count(*) FROM v_early_warning").fetchone()[0] == 5


def add_company(con, number, current_assets, net_assets, net_assets_prior, accounts_overdue=False):
    save_accounts(con, [{**BASE, "source_file": f"{number}.html", "company_number": number,
                         "current_assets": current_assets, "creditors_within_one_year": 100,
                         "net_assets": net_assets, "net_assets_prior": net_assets_prior}])
    con.execute(
        "INSERT INTO company_profile (company_number, snapshot_date, company_status, "
        "accounts_overdue, confirmation_statement_overdue, fetched_at) VALUES (?, ?, 'active', ?, FALSE, ?)",
        [number, date(2026, 12, 2), accounts_overdue, datetime(2026, 12, 2)],
    )


def test_current_ratio_below_1_is_shown_but_scores_nothing(con):
    # In the back-test it added almost nothing once net assets were known.
    add_company(con, "00000006", current_assets=50, net_assets=100, net_assets_prior=90)
    count, _, triggered, level = score(con, "00000006")
    assert (count, triggered, level) == (1, "current ratio < 1", "none")
    assert points(con, "00000006") == 0


def test_net_liabilities_with_low_current_ratio_is_low_not_medium(con):
    # The most common pair of signs: 2 signs, but only 1 point.
    add_company(con, "00000007", current_assets=50, net_assets=-5, net_assets_prior=-5)
    count, _, _, level = score(con, "00000007")
    assert (count, points(con, "00000007"), level) == (2, 1, "low")


def test_accounts_overdue_alone_is_medium(con):
    add_company(con, "00000008", current_assets=200, net_assets=100, net_assets_prior=90,
                accounts_overdue=True)
    assert (points(con, "00000008"), score(con, "00000008")[3]) == (2, "medium")


def test_turned_net_liabilities_alone_is_medium(con):
    add_company(con, "00000009", current_assets=200, net_assets=-5, net_assets_prior=10)
    assert (points(con, "00000009"), score(con, "00000009")[3]) == (3, "medium")


# --- Stage D step 3: late filing and the filing-history signs ------------------------

def add_incorporation(con, number, incorporated):
    # An older snapshot row: gives the incorporation date, while the newer API
    # profile still decides the status.
    con.execute("INSERT INTO company_snapshot (snapshot_date, company_number, company_status, "
                "incorporation_date) VALUES (?, ?, 'active', ?)",
                [date(2026, 11, 1), number, incorporated])


def add_late_filer(con, number, period_end, incorporated):
    save_accounts(con, [{"bulk_date": date(2026, 12, 1), "period_end": period_end,
                         "source_file": f"{number}.html", "company_number": number,
                         "current_assets": 200, "creditors_within_one_year": 100,
                         "net_assets": 100, "net_assets_prior": 90}])
    con.execute("INSERT INTO company_profile (company_number, snapshot_date, company_status, "
                "accounts_overdue, confirmation_statement_overdue, fetched_at) "
                "VALUES (?, ?, 'active', FALSE, FALSE, ?)",
                [number, date(2026, 12, 2), datetime(2026, 12, 2)])
    add_incorporation(con, number, incorporated)


def late(con, number):
    return con.execute("SELECT flag_last_accounts_filed_late, risk_points FROM v_early_warning "
                       "WHERE company_number = ?", [number]).fetchone()


def test_accounts_filed_after_the_deadline_are_late(con):
    # Year end Dec 2025: due 30 Sep 2026, arrived 1 Dec 2026.
    add_late_filer(con, "00000010", date(2025, 12, 31), date(2010, 5, 1))
    assert late(con, "00000010") == (True, 1)


def test_first_accounts_have_21_months_from_incorporation(con):
    # Incorporated Mar 2025, first year end Dec 2025: due 1 Dec 2026, not 30 Sep.
    add_late_filer(con, "00000011", date(2025, 12, 31), date(2025, 3, 1))
    assert late(con, "00000011") == (False, 0)


def test_late_filing_is_unknown_without_the_incorporation_date(con):
    # Company 1 has no snapshot row.
    assert late(con, "00000001") == (None, 0)


def add_filing_history(con, number, checked_on, *events):
    con.execute("INSERT INTO filing_history_checked VALUES (?, ?, ?)", [number, checked_on, len(events)])
    for i, (filed, type_) in enumerate(events):
        con.execute("INSERT INTO filing_event VALUES (?, ?, ?, ?, '')",
                    [number, f"{number}-{i}", filed, type_])


def history_signs(con, number):
    return con.execute("SELECT flag_director_left, flag_new_charge, risk_points, risk_level "
                       "FROM v_early_warning WHERE company_number = ?", [number]).fetchone()


def test_filing_history_signs_are_unknown_until_looked_up(con):
    assert history_signs(con, "00000003")[:2] == (None, None)


def test_director_left_and_new_charge_in_the_last_12_months(con):
    # Company 3: net liabilities (1). A director left in March, a charge in June.
    add_filing_history(con, "00000003", date(2026, 12, 10),
                       (date(2026, 3, 1), "TM01"), (date(2026, 6, 1), "MR01"))
    assert history_signs(con, "00000003") == (True, True, 7, "high")     # 1 + 3 + 3


def test_filings_older_than_12_months_do_not_count(con):
    add_filing_history(con, "00000003", date(2026, 12, 10), (date(2025, 12, 1), "TM01"))
    assert history_signs(con, "00000003") == (False, False, 1, "low")    # checked, none recent


def test_high_starts_at_5_points(con):
    # Company 5: net assets halved (2) + a director left (3) = 5.
    add_filing_history(con, "00000005", date(2026, 12, 10), (date(2026, 11, 1), "TM01"))
    assert history_signs(con, "00000005")[2:] == (5, "high")
