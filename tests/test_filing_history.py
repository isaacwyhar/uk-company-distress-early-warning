"""Stage D, step 3 tests: daily filing-history lookups for the riskier companies."""

from datetime import date

import pytest
import requests

from distress_radar import filing_history
from distress_radar.db import get_connection, save_accounts
from distress_radar.filing_history import companies_to_look_up, extract_events, look_up
from distress_radar.ratios import create_views

TODAY = date(2026, 12, 15)

PAGE = {"total_count": 4, "items": [
    {"transaction_id": "t1", "date": "2026-11-02", "type": "TM01", "category": "officers",
     "description": "termination-director-company-with-name-termination-date",
     "description_values": {"officer_name": "Jane Example", "termination_date": "2026-10-31"}},
    {"transaction_id": "t2", "date": "2026-09-01", "type": "AD01", "category": "address",
     "description": "change-registered-office-address-company-with-date-old-address-new-address",
     "description_values": {"old_address": "1 Old Street", "new_address": "2 New Road"}},
    {"transaction_id": "t3", "date": "2026-08-01", "type": "CS01", "category": "confirmation-statement",
     "description": "confirmation-statement-with-no-updates"},          # not a kept type
    {"transaction_id": "t4", "date": "2023-01-05", "type": "MR01", "category": "mortgage",
     "description": "mortgage-create-with-deed-with-charge-number"},    # older than 24 months
]}


def test_extract_keeps_useful_recent_filings_and_no_names():
    events, seen = extract_events("00000001", PAGE, TODAY)
    assert seen == 4
    assert [(e["transaction_id"], e["type"]) for e in events] == [("t1", "TM01"), ("t2", "AD01")]
    for text in ("Jane Example", "Old Street", "New Road"):
        assert text not in str(events)


class FakeResponse:
    def __init__(self, status, body=None):
        self.status_code, self.body, self.headers = status, body, {"Retry-After": "0"}

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)


class FakeSession:
    def __init__(self, answers):
        self.answers, self.urls = answers, []

    def get(self, url, **kwargs):
        self.urls.append(url)
        number = url.split("/company/")[1].split("/")[0]
        answer = self.answers[number]
        return answer.pop(0) if isinstance(answer, list) else answer


ACCOUNTS = [
    # Net liabilities: 1 point -> looked up.
    {"bulk_date": date(2026, 12, 1), "period_end": date(2026, 3, 31), "source_file": "1.html",
     "company_number": "00000001", "current_assets": 200, "creditors_within_one_year": 100,
     "net_assets": -5, "net_assets_prior": -5},
    # Turned net liabilities: 3 points -> looked up first.
    {"bulk_date": date(2026, 12, 1), "period_end": date(2026, 3, 31), "source_file": "2.html",
     "company_number": "00000002", "current_assets": 200, "creditors_within_one_year": 100,
     "net_assets": -5, "net_assets_prior": 10},
    # Healthy: 0 points -> not looked up.
    {"bulk_date": date(2026, 12, 1), "period_end": date(2026, 3, 31), "source_file": "3.html",
     "company_number": "00000003", "current_assets": 200, "creditors_within_one_year": 100,
     "net_assets": 100, "net_assets_prior": 90},
]


@pytest.fixture
def con():
    con = get_connection(":memory:")
    save_accounts(con, ACCOUNTS)
    create_views(con)
    return con


def test_only_companies_with_a_point_are_looked_up_riskiest_first(con):
    assert companies_to_look_up(con, 10, today=TODAY) == ["00000002", "00000001"]
    assert companies_to_look_up(con, 1, today=TODAY) == ["00000002"]


def test_companies_looked_up_recently_wait_30_days(con):
    con.execute("INSERT INTO filing_history_checked VALUES ('00000002', ?, 0)", [date(2026, 12, 1)])
    con.execute("INSERT INTO filing_history_checked VALUES ('00000001', ?, 0)", [date(2026, 11, 1)])
    assert companies_to_look_up(con, 10, today=TODAY) == ["00000001"]


def test_look_up_saves_events_and_the_check(con):
    session = FakeSession({"00000001": FakeResponse(200, PAGE), "00000002": FakeResponse(404)})
    counts = look_up(con, ["00000001", "00000002"], "key", session=session, today=TODAY, pause=0)
    assert counts == {"looked_up": 1, "events": 2, "not_found": 1, "failed": 0}
    assert con.execute("SELECT company_number, checked_on, filings_seen FROM filing_history_checked"
                       ).fetchall() == [("00000001", TODAY, 4)]
    # The director who left in November now counts: 1 + 3 points.
    assert con.execute("SELECT flag_director_left, flag_new_charge, risk_points FROM v_early_warning "
                       "WHERE company_number = '00000001'").fetchone() == (True, False, 4)


def test_one_failure_does_not_stop_the_others(con, monkeypatch):
    monkeypatch.setattr(filing_history.time, "sleep", lambda s: None)
    session = FakeSession({"00000001": FakeResponse(500), "00000002": FakeResponse(200, PAGE)})
    counts = look_up(con, ["00000001", "00000002"], "key", session=session, today=TODAY, pause=0)
    assert (counts["failed"], counts["looked_up"]) == (1, 1)


def test_a_rejected_key_stops_everything(con):
    session = FakeSession({"00000001": FakeResponse(401)})
    with pytest.raises(requests.HTTPError):
        look_up(con, ["00000001"], "bad", session=session, today=TODAY, pause=0)


def test_rate_limit_waits_and_retries(con, monkeypatch):
    monkeypatch.setattr(filing_history.time, "sleep", lambda s: None)
    session = FakeSession({"00000001": [FakeResponse(429), FakeResponse(200, PAGE)]})
    assert look_up(con, ["00000001"], "key", session=session, today=TODAY, pause=0)["looked_up"] == 1
    assert len(session.urls) == 2
