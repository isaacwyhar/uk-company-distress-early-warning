"""Week 7 tests: the monthly company snapshot and how it joins the warnings."""

import zipfile
from datetime import date, datetime

import pytest

from distress_radar.company_snapshot import (
    build_table,
    clean_rows,
    find_snapshot,
    load_snapshot,
    loaded_snapshot_date,
    status_code,
)
from distress_radar.db import get_connection, save_accounts
from distress_radar.ratios import create_views

# A cut-down copy of the real header: same quirks (spaces before some names),
# plus a column we do not keep (RegAddress.PostTown).
HEADER = ('CompanyName, CompanyNumber,RegAddress.PostTown,CompanyStatus,IncorporationDate,'
          'Accounts.NextDueDate,Accounts.LastMadeUpDate,Accounts.AccountCategory,'
          'Mortgages.NumMortOutstanding,SICCode.SicText_1, ConfStmtNextDueDate')


def line(name, number, status, accounts_due, conf_due, charges="0",
         sic="62020 - Information technology consultancy activities"):
    return (f'"{name}","{number}","LEEDS","{status}","01/04/2015","{accounts_due}",'
            f'"31/03/2025","MICRO ENTITY","{charges}","{sic}","{conf_due}"')


def make_zip(path, lines):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(path.stem + ".csv", "\n".join([HEADER, *lines]) + "\n")
    return path


def page(*names):
    return "".join(f'<a href="{n}">{n}</a>' for n in names)


# --- finding the files ------------------------------------------------------

def test_find_snapshot_picks_the_newest_complete_one():
    html = page("BasicCompanyData-2026-11-08-part1_2.zip", "BasicCompanyData-2026-11-08-part2_2.zip",
                "BasicCompanyData-2026-12-12-part2_2.zip", "BasicCompanyData-2026-12-12-part1_2.zip")
    assert find_snapshot(html) == (date(2026, 12, 12), [
        "BasicCompanyData-2026-12-12-part1_2.zip", "BasicCompanyData-2026-12-12-part2_2.zip"])


def test_half_published_snapshot_is_not_used():
    html = page("BasicCompanyData-2026-11-08-part1_1.zip",
                "BasicCompanyData-2026-12-12-part1_2.zip")  # part 2 of 2 missing
    assert find_snapshot(html) == (date(2026, 11, 8), ["BasicCompanyData-2026-11-08-part1_1.zip"])
    assert find_snapshot(page("BasicCompanyData-2026-12-12-part1_2.zip")) is None


# --- reading one ZIP --------------------------------------------------------

def test_status_words_become_api_codes():
    assert status_code("In Administration") == ("administration", None)
    assert status_code("Active - Proposal to Strike off") == ("active", "active-proposal-to-strike-off")
    assert status_code("RECEIVERSHIP") == ("receivership", None)
    assert status_code("Something New") == ("something new", None)  # kept, not lost
    assert status_code("") == (None, None)


def test_clean_rows_keeps_our_columns_and_mends_a_split_record(tmp_path):
    split = line("LONG HISTORY LTD", "00000009", "Active", "30/06/2027", "10/06/2027")
    # A stray line break right after a field, as in the real 12 Dec 2026 file:
    # the second piece starts with "," (an empty first field).
    cut = split.index('"30/06/2027"') + len('"30/06/2027"')
    first, second = split[:cut], split[cut:]
    zip_path = make_zip(tmp_path / "BasicCompanyData-2026-12-12-part1_1.zip", [
        line("ONE LTD", "00000001", "Liquidation", "31/12/2026", "01/01/2027"),
        first, second,
        "",                                   # blank line: skipped
    ])
    rows = list(clean_rows(zip_path))
    assert [r[0] for r in rows] == ["00000001", "00000009"]
    one = dict(zip(["company_number", "accounts_next_due", "last_accounts_made_up_to",
                    "accounts_category", "confirmation_statement_next_due", "charges_outstanding",
                    "incorporation_date", "sic_code", "company_status", "company_status_detail"],
                   rows[0]))
    assert one["company_status"] == "liquidation"
    assert one["confirmation_statement_next_due"] == "01/01/2027"   # the " ConfStmt..." column
    mended = dict(zip(["company_number", "accounts_next_due"], rows[1]))
    assert mended == {"company_number": "00000009", "accounts_next_due": "30/06/2027"}
    assert rows[1][4] == "10/06/2027"                                # fields after the break too


# --- building the table -----------------------------------------------------

def test_build_table_converts_types_and_replaces_the_last_snapshot(tmp_path):
    con = get_connection(":memory:")
    first = make_zip(tmp_path / "a.zip", [
        line("ONE LTD", "00000001", "Active", "31/12/2026", "01/01/2027", charges="2"),
        line("TWO LTD", "00000002", "Active", "", "not a date"),
    ])
    load_snapshot(con, date(2026, 11, 8), [first.name], raw_dir=tmp_path, keep_zips=True)
    row = con.execute(
        "SELECT snapshot_date, accounts_next_due, charges_outstanding, sic_code, incorporation_date "
        "FROM company_snapshot WHERE company_number = '00000001'").fetchall()[0]
    assert row == (date(2026, 11, 8), date(2026, 12, 31), 2, "62020", date(2015, 4, 1))
    # Empty or malformed dates become NULL instead of failing the load.
    assert con.execute("SELECT accounts_next_due, confirmation_statement_next_due "
                       "FROM company_snapshot WHERE company_number = '00000002'").fetchall() \
        == [(None, None)]

    second = make_zip(tmp_path / "b.zip", [
        line("ONE LTD", "00000001", "Liquidation", "31/12/2026", "01/01/2027")])
    load_snapshot(con, date(2026, 12, 12), [second.name], raw_dir=tmp_path, keep_zips=True)
    assert con.execute("SELECT company_number, company_status, snapshot_date "
                       "FROM company_snapshot").fetchall() \
        == [("00000001", "liquidation", date(2026, 12, 12))]   # old rows replaced, not added
    assert loaded_snapshot_date(con) == date(2026, 12, 12)
    assert second.exists()                                     # keep_zips / it was already there


def test_no_snapshot_loaded_yet():
    assert loaded_snapshot_date(get_connection(":memory:")) is None


# --- joining the warnings ---------------------------------------------------

ACCOUNTS = [  # three companies, all with net liabilities (1 flag each from the accounts)
    {"source_file": f"{n}.html", "company_number": n, "bulk_date": filed,
     "period_end": date(2026, 3, 31), "net_assets": -10, "net_assets_prior": -5}
    for n, filed in [("00000001", date(2026, 12, 1)), ("00000002", date(2026, 12, 1)),
                     ("00000003", date(2026, 12, 20))]
]


@pytest.fixture
def con(tmp_path):
    con = get_connection(":memory:")
    save_accounts(con, ACCOUNTS)
    create_views(con)
    snap = make_zip(tmp_path / "s.zip", [
        line("ONE LTD", "00000001", "Liquidation", "31/12/2026", "01/01/2027"),
        line("TWO LTD", "00000002", "Active", "30/11/2026", "01/12/2026"),    # both overdue
        line("THREE LTD", "00000003", "Active - Proposal to Strike off", "30/11/2026", "01/01/2027"),  # filed after
        line("OTHER LTD", "00000099", "Active", "30/11/2026", "01/01/2027"),  # no accounts
    ])
    build_table(con, date(2026, 12, 12), _clean_csv(tmp_path, snap))
    return con


def _clean_csv(tmp_path, zip_path):
    """The clean CSV that load_snapshot would write, without the download."""
    import csv
    from distress_radar.company_snapshot import CLEAN_COLUMNS
    out = tmp_path / "clean.csv"
    with open(out, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(CLEAN_COLUMNS)
        writer.writerows(clean_rows(zip_path))
    return out


def risk(con, number):
    return con.execute(
        "SELECT company_status, accounts_overdue, confirmation_statement_overdue, status_source, "
        "risk_level FROM v_early_warning WHERE company_number = ?", [number]).fetchall()[0]


def add_profile(con, number, day, status, accounts_overdue):
    con.execute(
        "INSERT INTO company_profile (company_number, snapshot_date, company_status, "
        "accounts_overdue, confirmation_statement_overdue, fetched_at) VALUES (?, ?, ?, ?, ?, ?)",
        [number, day, status, accounts_overdue, False, datetime.combine(day, datetime.min.time())])


def test_snapshot_fills_the_status_of_companies_never_looked_up(con):
    # Liquidation in the snapshot = insolvency status = high risk.
    assert risk(con, "00000001") == ("liquidation", False, False, "snapshot", "high")
    # Overdue is judged on the snapshot date (12 Dec): both deadlines had passed.
    # Net liabilities (1) + accounts overdue (2) + confirmation statement
    # overdue (1) = 4 points: medium (high starts at 5).
    assert risk(con, "00000002") == ("active", True, True, "snapshot", "medium")


def test_accounts_filed_after_the_snapshot_are_not_overdue(con):
    # Company 3's accounts reached us on 20 Dec, after the 12 Dec snapshot.
    assert risk(con, "00000003")[1] is False


def test_proposal_to_strike_off_in_the_snapshot_is_a_warning_sign(con):
    row = con.execute(
        "SELECT company_status, company_status_detail, flag_strike_off_proposal, flags_triggered "
        "FROM v_early_warning WHERE company_number = '00000003'").fetchall()[0]
    assert row[:3] == ("active", "active-proposal-to-strike-off", True)
    assert "proposal to strike off" in row[3]
    # A plain active company in the snapshot: checked, and fine.
    assert con.execute("SELECT flag_strike_off_proposal FROM v_early_warning "
                       "WHERE company_number = '00000002'").fetchall() == [(False,)]


def test_the_newer_source_wins(con):
    add_profile(con, "00000002", date(2026, 12, 15), "active", False)   # API newer
    add_profile(con, "00000001", date(2026, 12, 1), "active", False)    # API older
    assert risk(con, "00000002")[:4] == ("active", False, False, "api")
    assert risk(con, "00000001")[3] == "snapshot"
    # Same day: the API, the more detailed source, wins.
    add_profile(con, "00000003", date(2026, 12, 12), "active", True)
    assert risk(con, "00000003")[3] == "api"


def test_only_companies_with_accounts_are_used(con):
    assert con.execute("SELECT count(*) FROM v_latest_status "
                       "WHERE company_number = '00000099'").fetchall()[0][0] == 0
    assert con.execute("SELECT count(*) FROM v_company_risk").fetchall()[0][0] == 3
