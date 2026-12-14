"""Week 4, step 1 tests: the dashboard page."""

import json
import re
from datetime import date, datetime

import pytest

from distress_radar.dashboard import PLACEHOLDER, TEMPLATE, build, build_data, render
from distress_radar.db import get_connection, save_accounts
from distress_radar.ratios import create_views

BASE = {"bulk_date": date(2026, 12, 2), "period_end": date(2026, 3, 31)}
ACCOUNTS = [
    # turned net liabilities (3) + current ratio (0) + accounts overdue (2) -> high
    {**BASE, "source_file": "1.html", "company_number": "00000001", "current_assets": 50,
     "creditors_within_one_year": 100, "net_assets": -40, "net_assets_prior": 10},
    # net assets halved (2) + current ratio 0.5 (0) -> medium
    {**BASE, "source_file": "2.html", "company_number": "00000002", "current_assets": 50,
     "creditors_within_one_year": 100, "net_assets": 30, "net_assets_prior": 100},
    # healthy -> none; current ratio 25 is grouped into the 10+ bin
    {**BASE, "source_file": "3.html", "company_number": "00000003", "current_assets": 2500,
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
        ["00000001", date(2026, 12, 2), "Evil </script><script>alert(1)</script> Ltd", "active",
         True, False, datetime(2026, 12, 2)],
    )
    return con


def test_numbers(con):
    data = build_data(con)
    assert data["totals"]["companies"] == 3
    assert data["totals"]["with_profile"] == 1
    assert data["totals"]["with_status"] == 1   # status from the API profile
    assert {l["level"]: l["companies"] for l in data["levels"]} == {"high": 1, "medium": 1, "low": 0, "none": 1}
    # Listed riskiest first, and only high and medium.
    assert [c["company_number"] for c in data["companies"]] == ["00000001", "00000002"]
    # Filing signs are only checked where a profile exists.
    overdue = next(f for f in data["flags"] if f["flag"] == "Accounts overdue")
    assert (overdue["fired"], overdue["checked"]) == (1, 1)
    assert data["current_ratio"][-1] == {"bin_start": 10.0, "companies": 1}


def test_table_limit(con):
    assert len(build_data(con, table_rows=1)["companies"]) == 1


def test_company_names_cannot_break_out_of_the_data_block(con):
    html = render(build_data(con))
    block = re.search(r'<script id="dashboard-data" type="application/json">(.*?)</script>', html, re.S).group(1)
    assert "<" not in block                       # every "<" escaped as <
    names = [c["company_name"] for c in json.loads(block)["companies"]]
    assert "Evil </script><script>alert(1)</script> Ltd" in names   # still the real name


def test_page_never_inserts_data_as_html():
    script = TEMPLATE.read_text(encoding="utf-8")
    assert "innerHTML" not in script and "insertAdjacentHTML" not in script and "document.write" not in script
    assert script.count(PLACEHOLDER) == 1


def test_page_loads_nothing_from_other_websites():
    html = TEMPLATE.read_text(encoding="utf-8")
    assert not re.search(r'<(script|link|img)[^>]+(src|href)="https?://', html)


def test_build_writes_the_page(tmp_path):
    db = tmp_path / "distress.duckdb"
    c = get_connection(db)
    save_accounts(c, ACCOUNTS)
    c.close()
    out = build(db, tmp_path / "site" / "index.html")
    html = out.read_text(encoding="utf-8")
    assert html.startswith("<!DOCTYPE html>") and PLACEHOLDER not in html


def test_trend_carries_unchanged_levels_forward(con):
    # history stores a row only when a level CHANGES (week 3, step 3).
    rows = [("00000001", date(2026, 12, 9), "medium"), ("00000002", date(2026, 12, 9), "low"),
            ("00000001", date(2026, 12, 10), "high"),   # 00000002 unchanged -> no row
            ("00000003", date(2026, 12, 11), "none")]   # a company that appears later
    for number, day, level in rows:
        con.execute("INSERT INTO early_warning_history (company_number, snapshot_date, risk_level) "
                    "VALUES (?, ?, ?)", [number, day, level])
    trend = {t["day"]: (t["high"], t["medium"], t["low"], t["none"], t["companies"])
             for t in build_data(con)["trend"]}
    assert trend == {
        date(2026, 12, 9): (0, 1, 1, 0, 2),
        date(2026, 12, 10): (1, 0, 1, 0, 2),    # 00000002 still "low" from Dec 9
        date(2026, 12, 11): (1, 0, 1, 1, 3),
    }


def test_no_history_yet_gives_an_empty_trend(con):
    assert build_data(con)["trend"] == []
