"""Stage D tests: the back-test of the accounts warning signs."""

from datetime import date

import pytest

from distress_radar import backtest
from distress_radar.backtest import (Api, choose_filing, connect, evaluate, flags_for,
                                     insolvency_cases, months_before, qualifying_start,
                                     search_all, wilson_interval)


# --- Dates and the filing cut-off ----------------------------------------------------

@pytest.mark.parametrize("day, months, expected", [
    (date(2025, 6, 15), 3, date(2025, 3, 15)),
    (date(2025, 5, 31), 3, date(2025, 2, 28)),    # no 31 February: month end instead
    (date(2024, 5, 31), 3, date(2024, 2, 29)),    # leap year
    (date(2025, 1, 10), 12, date(2024, 1, 10)),
    (date(2025, 2, 10), 30, date(2022, 8, 10)),
])
def test_months_before(day, months, expected):
    assert months_before(day, months) == expected


# (transaction id, filing date, balance sheet date)
FILINGS = [
    ("old", date(2022, 9, 1), date(2021, 12, 31)),
    ("mid", date(2023, 9, 1), date(2022, 12, 31)),
    ("new", date(2024, 9, 1), date(2023, 12, 31)),
]


def test_choose_filing_takes_latest_public_before_the_cut_off():
    # Insolvency 1 Jan 2025: cut-off 1 Oct 2024, so "new" (filed 1 Sep 2024) counts.
    assert choose_filing(FILINGS, date(2025, 1, 1), 3)[0] == "new"


def test_choose_filing_ignores_accounts_filed_after_the_cut_off():
    # Insolvency 1 Nov 2024: cut-off 1 Aug 2024, "new" was not public yet.
    assert choose_filing(FILINGS, date(2024, 11, 1), 3)[0] == "mid"
    # 12-month lead time: cut-off 1 Nov 2023.
    assert choose_filing(FILINGS, date(2024, 11, 1), 12)[0] == "mid"


def test_choose_filing_rejects_accounts_that_are_too_old():
    # Insolvency mid-2026: the latest accounts ended Dec 2023, 30+ months earlier.
    assert choose_filing(FILINGS, date(2026, 7, 1), 3) is None


def test_choose_filing_with_no_filings_is_none():
    assert choose_filing([], date(2025, 1, 1), 3) is None


# --- Which insolvencies count -----------------------------------------------------------

INSOLVENCY = {
    "cases": [{
        "number": "1",
        "type": "creditors-voluntary-liquidation",
        "dates": [{"date": "2024-04-02", "type": "wound-up-on"}],
        "practitioners": [{"name": "A Person", "role": "practitioner"}],
    }],
    "status": ["liquidation"],
}


def test_insolvency_cases_keep_no_names():
    cases = insolvency_cases(INSOLVENCY)
    assert cases == [("1", "creditors-voluntary-liquidation", date(2024, 4, 2))]
    assert "A Person" not in str(cases)


@pytest.mark.parametrize("cases, expected", [
    ([("1", "creditors-voluntary-liquidation", date(2024, 4, 2))], date(2024, 4, 2)),
    ([("1", "compulsory-liquidation", date(2026, 6, 30))], date(2026, 6, 30)),
    ([("1", "in-administration", date(2025, 1, 5))], date(2025, 1, 5)),
    # Solvent liquidation: all debts paid, not a failure.
    ([("1", "members-voluntary-liquidation", date(2024, 4, 2))], None),
    # Outside the window.
    ([("1", "creditors-voluntary-liquidation", date(2023, 12, 31))], None),
    ([("1", "creditors-voluntary-liquidation", date(2026, 7, 1))], None),
    # First case was years earlier: the trouble started long before the window.
    ([("1", "corporate-voluntary-arrangement", date(2015, 3, 1)),
      ("2", "creditors-voluntary-liquidation", date(2024, 4, 2))], None),
    # Administration, then liquidation: the administration is the start.
    ([("2", "creditors-voluntary-liquidation", date(2025, 3, 1)),
      ("1", "in-administration", date(2024, 9, 1))], date(2024, 9, 1)),
    ([], None),
])
def test_qualifying_start(cases, expected):
    assert qualifying_start(cases) == expected


# --- The API wrapper ---------------------------------------------------------------------

class FakeResponse:
    def __init__(self, status_code, data=None, headers=None, content=b""):
        self.status_code = status_code
        self._data = data
        self.headers = headers or {}
        self.content = content

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(response=self)


class FakeSession:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def make_api(*responses):
    waits = []
    api = Api("test-key", session=FakeSession(*responses), sleep=waits.append, clock=lambda: 0.0)
    return api, waits


def test_api_spaces_calls_and_retries_after_rate_limit():
    api, waits = make_api(FakeResponse(429, headers={"Retry-After": "5"}),
                          FakeResponse(200, {"ok": True}))
    assert api.json("/company/1") == {"ok": True}
    assert 5 in waits                      # waited as the server asked
    assert api.calls == 2


def test_api_returns_none_for_not_found():
    api, _ = make_api(FakeResponse(404))
    assert api.json("/company/1/insolvency") is None


def test_download_follows_redirect_without_the_api_key():
    api, _ = make_api(FakeResponse(302, headers={"Location": "https://files.example/doc"}),
                      FakeResponse(200, content=b"<html/>"))
    assert api.download_ixbrl("https://document-api.example/doc/content") == b"<html/>"
    first, second = api.session.calls
    assert first[1]["auth"] == ("test-key", "")
    assert first[1]["headers"] == {"Accept": "application/xhtml+xml"}
    assert "auth" not in second[1]         # the key never goes to the file server


def test_download_retries_when_the_file_server_drops_the_connection():
    import requests
    redirect = FakeResponse(302, headers={"Location": "https://files.example/doc"})
    api, waits = make_api(redirect,
                          requests.ConnectionError("Remote end closed connection"),
                          FakeResponse(302, headers={"Location": "https://files.example/doc2"}),
                          FakeResponse(200, content=b"<html/>"))
    assert api.download_ixbrl("https://document-api.example/doc/content") == b"<html/>"
    assert 10 in waits                     # waited before trying again
    # Asked Companies House for a fresh link, then fetched the new one.
    assert [url for url, _ in api.session.calls][2:] == [
        "https://document-api.example/doc/content", "https://files.example/doc2"]


def test_download_gives_up_after_repeated_file_server_errors():
    redirect = FakeResponse(302, headers={"Location": "https://files.example/doc"})
    api, _ = make_api(redirect, FakeResponse(503), redirect, FakeResponse(503))
    with pytest.raises(RuntimeError, match="still failing"):
        api.download_ixbrl("https://document-api.example/doc/content", max_retries=1)


# --- Candidate search --------------------------------------------------------------------

class FakeSearchApi:
    """Pretends there are `per_day` companies incorporated every day."""

    def __init__(self, per_day):
        self.per_day = per_day
        self.calls = 0

    def json(self, path, **p):
        self.calls += 1
        start, end = date.fromisoformat(p["incorporated_from"]), date.fromisoformat(p["incorporated_to"])
        days = (end - start).days + 1
        hits = days * self.per_day
        first = p.get("start_index", 0)
        count = max(0, min(p["size"], hits - first))
        items = [{"company_number": f"{start.isoformat()}-{first + i}"} for i in range(count)]
        return {"hits": hits, "items": items}


def test_search_splits_ranges_that_are_too_big():
    api = FakeSearchApi(per_day=100)
    items = search_all(api, "liquidation", date(2020, 1, 1), date(2020, 12, 31))
    assert len(items) == 366 * 100        # every company found once, none twice
    assert len({i["company_number"] for i in items}) == len(items)


# --- The signs and the result table ------------------------------------------------------

def add_accounts(con, transaction_id, number, filing_date, **figures):
    row = {"source_file": transaction_id, "bulk_date": filing_date, "company_number": number,
           "period_end": date(2023, 12, 31), **figures}
    names = list(row)
    con.execute(f"INSERT INTO bt_accounts ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
                list(row.values()))


@pytest.fixture
def con():
    return connect(":memory:")


def test_flags_come_from_the_daily_sql(con):
    # Same figures as the daily early-warning tests.
    add_accounts(con, "t2", "00000002", date(2024, 6, 1), current_assets=50,
                 creditors_within_one_year=100, net_assets=-40, net_assets_prior=10)
    add_accounts(con, "t3", "00000003", date(2024, 6, 1), current_assets=120,
                 creditors_within_one_year=100, net_assets=-5, net_assets_prior=-5)
    add_accounts(con, "t5", "00000005", date(2024, 6, 1), current_assets=200,
                 creditors_within_one_year=100, net_assets=30, net_assets_prior=100)
    flags = flags_for(con, ["t2", "t3", "t5"])
    assert flags["00000002"] == {"flag_turned_net_liabilities": True, "flag_net_liabilities": False,
                                 "flag_net_assets_halved": False, "flag_current_ratio_below_1": True,
                                 "risk_points": 3}
    assert flags["00000003"]["flag_net_liabilities"] is True
    assert flags["00000003"]["flag_turned_net_liabilities"] is False
    assert flags["00000005"]["flag_net_assets_halved"] is True


def test_evaluate_counts_signs_and_missing_accounts(con):
    # One case with accounts showing net liabilities, one control that is
    # healthy, one control with no accounts filed in time.
    for number, grp in (("C1", "case"), ("K1", "control"), ("K2", "control")):
        con.execute("INSERT INTO bt_sample VALUES (?, ?, ?, 'C1', ?, now())",
                    [number, grp, date(2025, 3, 1), date(2015, 1, 1)])
    for number, tid in (("C1", "tc"), ("K1", "tk")):
        con.execute("INSERT INTO bt_filing VALUES (?, ?, ?, ?, 'accounts', 'url')",
                    [number, tid, date(2024, 9, 1), date(2023, 12, 31)])
        con.execute("INSERT INTO bt_document VALUES (?, 'parsed', now())", [tid])
    add_accounts(con, "tc", "C1", date(2024, 9, 1), current_assets=50,
                 creditors_within_one_year=100, net_assets=-20, net_assets_prior=-10)
    add_accounts(con, "tk", "K1", date(2024, 9, 1), current_assets=200,
                 creditors_within_one_year=100, net_assets=100, net_assets_prior=90)

    rows = {(r["group"], r["measure"]): r for r in evaluate(con, 3)}
    assert rows[("case", "flag_net_liabilities")]["hits"] == 1
    assert rows[("case", "signs on: 2+")]["hits"] == 1          # net liabilities + current ratio
    assert rows[("case", "points: 2+ (medium)")]["hits"] == 0   # ...but that is only 1 point
    assert rows[("control", "flag_net_liabilities")]["hits"] == 0
    assert rows[("control", "flag_net_liabilities")]["known"] == 1
    assert rows[("control", "coverage: no_recent_accounts")]["hits"] == 1
    assert rows[("control", "coverage: parsed")]["hits"] == 1


def test_wilson_interval():
    low, high = wilson_interval(6, 20)
    assert round(low, 3) == 0.145 and round(high, 3) == 0.519
    assert wilson_interval(0, 0) is None
    assert wilson_interval(0, 10)[0] == 0.0


def test_backtest_uses_its_own_database():
    assert backtest.BACKTEST_DB_PATH.name == "backtest.duckdb"


def test_company_without_insolvency_cases_is_not_a_case(con):
    api, _ = make_api(FakeResponse(200, {"cases": []}))
    assert backtest.check_insolvency(con, api, "00000009") is None
    # Remembered as checked, so a re-run does not ask the API again.
    assert backtest.check_insolvency(con, api, "00000009") is None
    assert api.calls == 1


def test_company_that_never_filed_accounts_is_handled(con):
    api, _ = make_api(FakeResponse(200, {"items": [], "total_count": 0}))
    backtest.fetch_company(con, api, "00000010", date(2025, 3, 1))
    assert con.execute("SELECT count(*) FROM bt_filing_checked").fetchone()[0] == 1
    assert con.execute("SELECT count(*) FROM bt_document").fetchone()[0] == 0
