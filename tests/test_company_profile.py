"""Step 3 tests: company profile API (no internet or real key needed).

Instead of calling the real API we use a FakeSession that returns
answers we prepared. This keeps tests fast, free and repeatable.
"""

from datetime import date

import pytest
import requests

from distress_radar import company_profile
from distress_radar.company_profile import (
    extract_profile_fields,
    fetch_company_profile,
    fetch_profiles,
    normalise_company_number,
)
from distress_radar.db import get_connection, save_company_profiles

# Shaped like a real API answer, trimmed to the parts we use.
SAMPLE_PROFILE = {
    "company_number": "00021205",
    "company_name": "EXAMPLE TRADING LIMITED",
    "company_status": "active",
    "accounts": {
        "overdue": False,  # deprecated field...
        "next_accounts": {"overdue": True, "due_on": "2026-03-31"},  # ...the new one wins
        "last_accounts": {"made_up_to": "2024-06-30", "period_end_on": "2024-06-30"},
    },
    "confirmation_statement": {"overdue": False, "next_due": "2026-01-15"},
    "has_insolvency_history": False,
}


class FakeResponse:
    def __init__(self, status_code, data=None, headers=None):
        self.status_code = status_code
        self._data = data
        self.headers = headers or {}

    def json(self):
        return self._data

    def raise_for_status(self):
        # Same error type as the real `requests` library raises.
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)


class FakeSession:
    """Returns the prepared responses in order and remembers each call."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, auth=None, timeout=None):
        self.calls.append({"url": url, "auth": auth})
        return self.responses.pop(0)


@pytest.mark.parametrize("raw, expected", [
    ("21205", "00021205"),        # leading zeros restored
    (" sc702592 ", "SC702592"),   # spaces trimmed, upper-cased
    ("00021205", "00021205"),
])
def test_normalise_company_number(raw, expected):
    assert normalise_company_number(raw) == expected


def test_fetch_sends_key_as_basic_auth_user():
    session = FakeSession(FakeResponse(200, SAMPLE_PROFILE))
    fetch_company_profile("21205", "test-key", session=session)
    assert session.calls[0]["url"].endswith("/company/00021205")
    assert session.calls[0]["auth"] == ("test-key", "")


def test_fetch_returns_none_when_company_not_found():
    assert fetch_company_profile("99999999", "k", session=FakeSession(FakeResponse(404))) is None


def test_fetch_retries_after_rate_limit(monkeypatch):
    monkeypatch.setattr(company_profile.time, "sleep", lambda s: None)  # don't really wait
    session = FakeSession(FakeResponse(429, headers={"Retry-After": "1"}),
                          FakeResponse(200, SAMPLE_PROFILE))
    assert fetch_company_profile("00021205", "k", session=session)["company_status"] == "active"
    assert len(session.calls) == 2


def test_bad_api_key_raises_error():
    with pytest.raises(requests.HTTPError, match="401"):
        fetch_company_profile("00021205", "wrong", session=FakeSession(FakeResponse(401)))


def test_extract_profile_fields():
    row = extract_profile_fields(SAMPLE_PROFILE)
    assert row["company_status"] == "active"
    assert row["accounts_overdue"] is True                # new field preferred
    assert row["accounts_next_due"] == date(2026, 3, 31)
    assert row["last_accounts_made_up_to"] == date(2024, 6, 30)
    assert row["confirmation_statement_overdue"] is False
    assert row["confirmation_statement_next_due"] == date(2026, 1, 15)


def test_extract_handles_missing_sections():
    # e.g. a dissolved company with no accounts / confirmation sections
    row = extract_profile_fields({"company_number": "01234567", "company_status": "dissolved"})
    assert row["accounts_overdue"] is None
    assert row["confirmation_statement_overdue"] is None


def test_same_day_rerun_keeps_one_row_per_company():
    con = get_connection(":memory:")
    row = extract_profile_fields(SAMPLE_PROFILE)
    save_company_profiles(con, [row])
    save_company_profiles(con, [row])
    assert con.execute("SELECT count(*) FROM company_profile").fetchone()[0] == 1
    status = con.execute("SELECT raw_json->>'company_status' FROM company_profile").fetchone()[0]
    assert status == "active"  # raw JSON is queryable with SQL


def test_one_failing_company_does_not_stop_the_rest(monkeypatch):
    monkeypatch.setattr(company_profile.time, "sleep", lambda s: None)
    session = FakeSession(FakeResponse(500),                      # server error: skip it
                          FakeResponse(404),                      # not found
                          FakeResponse(200, SAMPLE_PROFILE))      # fine
    rows, not_found, failed = fetch_profiles(["11111111", "22222222", "00021205"], "k", session=session)
    assert failed == ["11111111"]
    assert not_found == ["22222222"]
    assert [r["company_number"] for r in rows] == ["00021205"]


def test_bad_api_key_stops_the_whole_run(monkeypatch):
    # With a wrong key every call would fail, so stop at once instead of 500 times.
    monkeypatch.setattr(company_profile.time, "sleep", lambda s: None)
    session = FakeSession(FakeResponse(401), FakeResponse(200, SAMPLE_PROFILE))
    with pytest.raises(requests.HTTPError):
        fetch_profiles(["00021205", "00021205"], "wrong", session=session)
    assert len(session.calls) == 1
