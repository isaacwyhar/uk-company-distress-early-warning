"""Week 2, step 1 tests: ratio views give the numbers an accountant expects."""

from datetime import date

import pytest

from distress_radar.db import get_connection, save_accounts
from distress_radar.ratios import create_views

# Small hand-made companies, each covering one situation.
ROWS = [
    {   # Healthy: current ratio 2.0, cash ratio 0.5, net assets up 25%.
        "source_file": "healthy.html", "company_number": "00000001", "bulk_date": date(2026, 12, 1),
        "period_end": date(2026, 3, 31), "total_assets": 300, "current_assets": 200,
        "current_assets_prior": 150, "creditors_within_one_year": 100,
        "creditors_within_one_year_prior": 100, "net_assets": 250, "net_assets_prior": 200,
        "cash": 50, "cash_prior": 80,
    },
    {   # Distressed: net assets went from +10 to -40; current ratio 0.5.
        "source_file": "distressed.html", "company_number": "00000002", "bulk_date": date(2026, 12, 1),
        "period_end": date(2026, 3, 31), "total_assets": 60, "current_assets": 50,
        "creditors_within_one_year": 100, "net_assets": -40, "net_assets_prior": 10,
    },
    {   # No creditors and no cash disclosed: ratios must be NULL, not errors or 0.
        "source_file": "no_creditors.html", "company_number": "00000003", "bulk_date": date(2026, 12, 1),
        "period_end": date(2026, 3, 31), "current_assets": 80, "creditors_within_one_year": 0,
        "net_assets": 80,
    },
    # Same company filed twice: older year and newer year.
    {"source_file": "c4_2025.html", "company_number": "00000004", "bulk_date": date(2026, 11, 1),
     "period_end": date(2025, 3, 31), "current_assets": 100, "creditors_within_one_year": 50, "net_assets": 50},
    {"source_file": "c4_2026.html", "company_number": "00000004", "bulk_date": date(2026, 12, 1),
     "period_end": date(2026, 3, 31), "current_assets": 90, "creditors_within_one_year": 100, "net_assets": -10},
    {   # Outlier: £1 of creditors (real case seen in the data).
        "source_file": "outlier.html", "company_number": "00000005", "bulk_date": date(2026, 12, 1),
        "period_end": date(2026, 3, 31), "current_assets": 46286, "creditors_within_one_year": 1,
        "net_assets": 46285, "net_assets_prior": 1,
    },
]


@pytest.fixture
def con():
    con = get_connection(":memory:")
    save_accounts(con, ROWS)
    create_views(con)
    return con


def ratios_for(con, company_number, view="v_latest_ratios"):
    """Fetch one company's row from a view as a {column: value} dict."""
    cursor = con.execute(f"SELECT * FROM {view} WHERE company_number = ?", [company_number])
    columns = [c[0] for c in cursor.description]
    return dict(zip(columns, cursor.fetchone()))


def test_healthy_company(con):
    r = ratios_for(con, "00000001")
    assert r["current_ratio"] == 2.0
    assert r["current_ratio_prior"] == 1.5
    assert r["cash_ratio"] == 0.5
    assert r["net_current_assets"] == 100
    assert r["short_term_debt_to_assets"] == 0.33
    assert r["net_assets_change"] == 50
    assert r["net_assets_change_pct"] == 0.25
    assert r["cash_change"] == -30
    assert r["is_net_liabilities"] is False


def test_distressed_company_is_flagged(con):
    r = ratios_for(con, "00000002")
    assert r["current_ratio"] == 0.5
    assert r["is_net_liabilities"] is True
    assert r["turned_net_liabilities"] is True
    assert r["is_net_current_liabilities"] is True
    assert r["net_assets_change_pct"] == -5.0  # fell by 5x last year's net assets


def test_zero_or_missing_figures_give_null_not_error(con):
    r = ratios_for(con, "00000003")
    assert r["current_ratio"] is None   # 80 / 0 -> NULL ("not meaningful")
    assert r["cash_ratio"] is None      # cash not disclosed -> unknown
    # No prior year, but net assets are positive now, so it certainly did not
    # "turn" negative: SQL gives FALSE AND NULL = FALSE (not NULL).
    assert r["turned_net_liabilities"] is False


def test_latest_view_keeps_only_newest_filing(con):
    all_rows = con.execute(
        "SELECT count(*) FROM v_accounts_ratios WHERE company_number = '00000004'"
    ).fetchone()[0]
    assert all_rows == 2
    r = ratios_for(con, "00000004")
    assert r["period_end"] == date(2026, 3, 31)
    assert r["current_ratio"] == 0.9


def test_outliers_are_capped_but_raw_value_kept(con):
    r = ratios_for(con, "00000005")
    assert r["current_ratio"] == 46286          # raw, for checking
    assert r["current_ratio_capped"] == 10      # for averages and models
    assert r["net_assets_change_pct_capped"] == 10


def test_capping_keeps_unknown_as_unknown(con):
    # The LEAST(NULL, 10) = 10 trap: an undisclosed cash figure must stay NULL.
    r = ratios_for(con, "00000003")
    assert r["cash_ratio_capped"] is None
    assert r["current_ratio_capped"] is None    # creditors were 0
    assert ratios_for(con, "00000001")["current_ratio_capped"] == 2.0  # normal value untouched


def test_views_work_on_empty_database():
    con = get_connection(":memory:")
    create_views(con)  # must not fail before any data is loaded
    assert con.execute("SELECT count(*) FROM v_latest_ratios").fetchone()[0] == 0
