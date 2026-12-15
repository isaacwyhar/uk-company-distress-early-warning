"""Stage D, step 3 tests: register signs rebuilt from dated filing history."""

from datetime import date

import pytest

from distress_radar.backtest import connect
from distress_radar.backtest_register import (REGISTER_SIGNS, accounts_due, create_tables,
                                              evaluate_register, filing_events, register_signs)

INCORPORATED = date(2015, 3, 10)


def event(filed, type_, description="", made_up=None, new_date=None, category="x"):
    return {"filing_date": filed, "category": category, "type": type_,
            "description": description, "made_up_date": made_up, "new_date": new_date}


# A company that files on time every year: accounts by September for a December
# year end, confirmation statement every March.
ON_TIME = [
    event(date(2023, 9, 1), "AA", made_up=date(2022, 12, 31)),
    event(date(2024, 9, 1), "AA", made_up=date(2023, 12, 31)),
    event(date(2024, 3, 15), "CS01", made_up=date(2024, 3, 10)),
]


def test_company_filing_on_time_has_no_register_sign():
    signs = register_signs(ON_TIME, INCORPORATED, date(2025, 1, 1))
    assert set(signs) == set(REGISTER_SIGNS)
    assert not any(signs.values())


def test_accounts_become_overdue_nine_months_after_the_next_year_end():
    # Last accounts to Dec 2023 -> next to Dec 2024, due 30 Sep 2025.
    assert accounts_due(ON_TIME, INCORPORATED, date(2025, 1, 1)) == date(2025, 9, 30)
    assert register_signs(ON_TIME, INCORPORATED, date(2025, 9, 30))["accounts_overdue"] is False
    assert register_signs(ON_TIME, INCORPORATED, date(2025, 10, 1))["accounts_overdue"] is True


def test_only_filings_made_by_the_cut_off_count():
    # On the cut-off 31 Aug 2024 the Dec 2023 accounts were not filed yet (they
    # were filed on 1 Sep), but they were not due until 30 Sep 2024 either.
    assert register_signs(ON_TIME, INCORPORATED, date(2024, 8, 31))["accounts_overdue"] is False
    # Without the 2024 filing, by November 2024 they are overdue.
    assert register_signs(ON_TIME[:1] + ON_TIME[2:], INCORPORATED,
                          date(2024, 11, 1))["accounts_overdue"] is True


def test_change_of_year_end_moves_the_deadline():
    events = ON_TIME + [event(date(2024, 10, 1), "AA01", made_up=date(2024, 12, 31),
                              new_date=date(2025, 6, 30))]
    assert accounts_due(events, INCORPORATED, date(2025, 1, 1)) == date(2026, 3, 30)


def test_first_accounts_are_due_21_months_after_incorporation():
    assert accounts_due([], date(2024, 1, 15), date(2025, 1, 1)) == date(2025, 10, 15)


def test_confirmation_statement_overdue_after_a_year_and_14_days():
    assert register_signs(ON_TIME, INCORPORATED, date(2025, 3, 24))["confirmation_statement_overdue"] is False
    assert register_signs(ON_TIME, INCORPORATED, date(2025, 3, 25))["confirmation_statement_overdue"] is True


def test_strike_off_proposal_until_discontinued():
    notice = event(date(2024, 5, 7), "GAZ1", "gazette-notice-compulsary")   # API spelling
    assert register_signs(ON_TIME + [notice], INCORPORATED, date(2024, 6, 1))["strike_off_proposal"] is True
    brought_up_to_date = event(date(2024, 6, 20), "DISS40", "gazette-filings-brought-up-to-date")
    signs = register_signs(ON_TIME + [notice, brought_up_to_date], INCORPORATED, date(2024, 7, 1))
    assert signs["strike_off_proposal"] is False
    assert signs["earlier_strike_off_notice"] is True      # the history remains


def test_voluntary_strike_off_notice_is_not_a_compulsory_proposal():
    notice = event(date(2024, 5, 7), "GAZ1", "gazette-notice-voluntary")
    assert register_signs(ON_TIME + [notice], INCORPORATED, date(2024, 6, 1))["strike_off_proposal"] is False


def test_late_last_accounts():
    late = [event(date(2024, 11, 20), "AA", made_up=date(2023, 12, 31))]
    assert register_signs(late, INCORPORATED, date(2025, 1, 1))["last_accounts_filed_late"] is True
    assert register_signs(ON_TIME, INCORPORATED, date(2025, 1, 1))["last_accounts_filed_late"] is False


def test_recent_events_count_for_12_months_only():
    left = [event(date(2024, 2, 1), "TM01")]
    assert register_signs(left, INCORPORATED, date(2025, 1, 31))["director_left"] is True
    assert register_signs(left, INCORPORATED, date(2025, 2, 1))["director_left"] is False


def test_company_not_yet_incorporated_is_unknown():
    signs = register_signs([], date(2025, 6, 1), date(2025, 1, 1))
    assert all(v is None for v in signs.values())


class FakeApi:
    def __init__(self, pages):
        self.pages, self.calls = pages, 0

    def json(self, path, **params):
        self.calls += 1
        return self.pages[params["start_index"]]


def test_filing_events_keep_no_names_or_addresses():
    item = {"transaction_id": "t1", "date": "2024-02-01", "category": "officers", "type": "TM01",
            "description": "termination-director-company-with-name-termination-date",
            "description_values": {"officer_name": "Jane Example", "termination_date": "2024-01-31"}}
    office = {"transaction_id": "t2", "date": "2024-03-01", "category": "address", "type": "AD01",
              "description": "change-registered-office-address-company-with-date-old-address-new-address",
              "description_values": {"old_address": "1 Old Street", "new_address": "2 New Road"}}
    api = FakeApi({0: {"items": [item], "total_count": 2}, 1: {"items": [office], "total_count": 2}})
    rows = filing_events(api, "00000001")
    assert api.calls == 2                       # follows the pages
    assert [r[4] for r in rows] == ["TM01", "AD01"]
    for text in ("Jane Example", "Old Street", "New Road"):
        assert text not in str(rows)


def test_evaluate_register_counts_cases_and_controls(tmp_path):
    con = connect(tmp_path / "bt.duckdb")
    create_tables(con)
    for number, grp in (("C1", "case"), ("K1", "control")):
        con.execute("INSERT INTO bt_sample VALUES (?, ?, ?, 'C1', ?, now())",
                    [number, grp, date(2025, 6, 1), INCORPORATED])
        con.execute("INSERT INTO bt_event_checked VALUES (?, now())", [number])
    # The case never filed a confirmation statement after March 2023.
    con.execute("INSERT INTO bt_event VALUES ('C1', 'a', '2023-03-15', 'x', 'CS01', '', '2023-03-10', NULL)")
    con.execute("INSERT INTO bt_event VALUES ('K1', 'b', '2025-02-15', 'x', 'CS01', '', '2025-02-10', NULL)")
    rows = {(r["group"], r["measure"]): r for r in evaluate_register(con, 3)}
    assert rows[("case", "confirmation_statement_overdue")]["hits"] == 1
    assert rows[("control", "confirmation_statement_overdue")]["hits"] == 0
    assert rows[("control", "confirmation_statement_overdue")]["known"] == 1
