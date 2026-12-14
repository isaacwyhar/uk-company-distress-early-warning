"""Back-test of the four accounts warning signs (stage D).

Question: were the signs already on in the accounts that were public BEFORE a
company entered insolvency, and more often than in companies that survived?
Design: docs/backtest-design.md (case-control, two survivors per failure).

Run it in four steps (each can be stopped and re-run; finished work is kept):
    python -m distress_radar.backtest candidates          # list insolvent companies
    python -m distress_radar.backtest sample --cases 50   # pick cases + 2 controls each
    python -m distress_radar.backtest fetch               # filing history + old accounts
    python -m distress_radar.backtest evaluate            # the result tables

Everything is stored in its own database, data/processed/backtest.duckdb, so the
daily database is never touched. Only company numbers, dates, case types and
accounts figures are kept: no names of people (insolvency practitioners and
directors are personal data).

API calls are spaced 1 second apart, half the Companies House limit of 600 per
5 minutes, so the daily workflow keeps its share of the limit.
"""

import argparse
import math
import random
import time
from datetime import date, datetime, timedelta

import duckdb
import requests

from distress_radar.config import PROCESSED_DIR, get_api_key
from distress_radar.db import ACCOUNTS_COLUMNS, get_connection, save_accounts
from distress_radar.ixbrl_parser import parse_ixbrl
from distress_radar.ratios import create_views

API_BASE = "https://api.company-information.service.gov.uk"
BACKTEST_DB_PATH = PROCESSED_DIR / "backtest.duckdb"
SECONDS_BETWEEN_CALLS = 1.0

# Insolvencies that started in this window are the "cases".
WINDOW_START = date(2024, 1, 1)
WINDOW_END = date(2026, 6, 30)

# Insolvent procedures only. A members' voluntary liquidation is SOLVENT (all
# debts paid, e.g. the owner retires), so it is not a failure. Voluntary
# arrangements and receiverships are left out too (see the design, section 3).
CASE_TYPES = {
    "creditors-voluntary-liquidation",
    "compulsory-liquidation",
    "in-administration",
    "administration-order",
}

# Lead times: the accounts must have been PUBLIC this many months before the
# reference date (the insolvency start). 3 = main analysis, 12 = "real early warning".
LEAD_MONTHS = (3, 12)
# ...and not older than this: accounts for a year that ended 30+ months before
# the failure say little about the company at the time.
MAX_AGE_MONTHS = 30

# The four signs that come from the accounts (same columns as v_early_warning).
ACCOUNTS_FLAGS = [
    "flag_turned_net_liabilities",
    "flag_net_liabilities",
    "flag_net_assets_halved",
    "flag_current_ratio_below_1",
]

SEARCH_PAGE = 5000      # most rows advanced search returns per call
SEARCH_WINDOW = 10000   # it cannot read past about the 10,000th row


# --- Small helpers -------------------------------------------------------------

def months_before(day: date, months: int) -> date:
    """The same day `months` earlier (the 31st becomes the month's last day)."""
    month_index = day.year * 12 + day.month - 1 - months
    year, month = divmod(month_index, 12)
    month += 1
    for d in (day.day, 30, 29, 28):
        try:
            return date(year, month, d)
        except ValueError:
            continue
    raise ValueError(day)


def to_date(value) -> date | None:
    return date.fromisoformat(value[:10]) if value else None


def wilson_interval(hits: int, total: int, z: float = 1.96) -> tuple[float, float] | None:
    """95% confidence interval for a share (Wilson's method).

    A share from a sample is an estimate: 6 out of 20 is "30%, but somewhere
    between about 15% and 52%". Wilson's formula stays sensible near 0% and 100%
    and with small samples, where the textbook "p ± 1.96 × standard error" fails.
    """
    if total == 0:
        return None
    p = hits / total
    centre = (p + z * z / (2 * total)) / (1 + z * z / total)
    margin = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / (1 + z * z / total)
    return max(0.0, centre - margin), min(1.0, centre + margin)


# --- The API ---------------------------------------------------------------------

class Api:
    """Companies House API calls, spaced out, with retries on "too many requests".

    `session` and `sleep` can be swapped for fakes in tests.
    """

    def __init__(self, api_key: str, session=None, sleep=time.sleep, clock=time.monotonic):
        self.api_key = api_key
        self.session = session or requests.Session()
        self.sleep = sleep
        self.clock = clock
        self.last_call = None
        self.calls = 0

    def _wait_turn(self):
        if self.last_call is not None:
            gap = SECONDS_BETWEEN_CALLS - (self.clock() - self.last_call)
            if gap > 0:
                self.sleep(gap)
        self.last_call = self.clock()
        self.calls += 1

    def get(self, url: str, params=None, headers=None, max_retries: int = 4):
        """GET with auth. Returns the response; None for 404 (= nothing there)."""
        for attempt in range(max_retries + 1):
            self._wait_turn()
            try:
                response = self.session.get(url, params=params, headers=headers,
                                            auth=(self.api_key, ""), timeout=60,
                                            allow_redirects=False)
            except (requests.ConnectionError, requests.Timeout):
                if attempt == max_retries:
                    raise
                self.sleep(10 * (attempt + 1))
                continue
            if response.status_code == 404:
                return None
            if response.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
                # 429 = rate limited: wait as long as the server asks (default 60 s).
                wait = int(response.headers.get("Retry-After", 60)) if response.status_code == 429 \
                    else 10 * (attempt + 1)
                print(f"  HTTP {response.status_code}, waiting {wait}s...")
                self.sleep(wait)
                continue
            if response.status_code not in (200, 302, 303, 307):
                response.raise_for_status()
            return response
        raise RuntimeError(f"Still failing after {max_retries} retries: {url}")

    def json(self, path: str, **params) -> dict | None:
        response = self.get(API_BASE + path, params=params or None)
        return None if response is None else response.json()

    def download_ixbrl(self, document_url: str, max_retries: int = 4) -> bytes | None:
        """The iXBRL file of one filing (None if there is none).

        The document API answers with a redirect to the file's real location.
        That second request goes WITHOUT the API key: the key is only for
        Companies House, never for another server.

        If the file server drops the connection or has an error, both steps are
        tried again: the redirect link is short-lived, so a fresh one is asked for.
        """
        for attempt in range(max_retries + 1):
            response = self.get(document_url, headers={"Accept": "application/xhtml+xml"})
            if response is None:
                return None
            if response.status_code not in (302, 303, 307):
                return response.content
            try:
                file_response = self.session.get(response.headers["Location"], timeout=120)
                if file_response.status_code < 500:
                    file_response.raise_for_status()
                    return file_response.content
                problem = f"HTTP {file_response.status_code}"
            except (requests.ConnectionError, requests.Timeout) as error:
                problem = type(error).__name__
            if attempt == max_retries:
                raise RuntimeError(f"File server still failing after {max_retries} retries: "
                                   f"{document_url} ({problem})")
            wait = 10 * (attempt + 1)
            print(f"  File server: {problem}, waiting {wait}s...")
            self.sleep(wait)


# --- Storage -------------------------------------------------------------------------

def connect(db_path=BACKTEST_DB_PATH) -> duckdb.DuckDBPyConnection:
    """Open the back-test database and create its tables if needed."""
    con = get_connection(db_path)
    con.execute("""
        CREATE TABLE IF NOT EXISTS bt_candidate (      -- insolvent companies from the search
            company_number VARCHAR PRIMARY KEY,
            company_status VARCHAR,
            incorporation_date DATE,
            listed_at TIMESTAMP)""")
    con.execute("""
        CREATE TABLE IF NOT EXISTS bt_insolvency_case ( -- one row per case, no names
            company_number VARCHAR,
            case_number VARCHAR,
            case_type VARCHAR,
            start_date DATE,                            -- earliest date of the case
            PRIMARY KEY (company_number, case_number))""")
    con.execute("""
        CREATE TABLE IF NOT EXISTS bt_insolvency_checked (
            company_number VARCHAR PRIMARY KEY,
            checked_at TIMESTAMP)""")
    con.execute("""
        CREATE TABLE IF NOT EXISTS bt_sample (           -- the companies in the back-test
            company_number VARCHAR PRIMARY KEY,
            grp VARCHAR,                                -- 'case' or 'control'
            reference_date DATE,                        -- insolvency start (control: its case's)
            matched_case VARCHAR,                       -- control: the case it is paired with
            incorporation_date DATE,
            sampled_at TIMESTAMP)""")
    con.execute("""
        CREATE TABLE IF NOT EXISTS bt_filing (           -- accounts filings (type AA)
            company_number VARCHAR,
            transaction_id VARCHAR PRIMARY KEY,
            filing_date DATE,
            made_up_date DATE,
            description VARCHAR,                        -- e.g. accounts-with-accounts-type-micro-entity
            document_metadata VARCHAR)""")
    con.execute("""
        CREATE TABLE IF NOT EXISTS bt_filing_checked (
            company_number VARCHAR PRIMARY KEY,
            checked_at TIMESTAMP)""")
    con.execute("""
        CREATE TABLE IF NOT EXISTS bt_document (         -- what happened to each chosen filing
            transaction_id VARCHAR PRIMARY KEY,
            outcome VARCHAR,                            -- parsed / no_ixbrl / no_figures / not_found
            fetched_at TIMESTAMP)""")
    # Parsed accounts, in exactly the daily table's shape, so the daily SQL
    # (ratios.sql + early_warning.sql) can run on them unchanged.
    # source_file = the filing's transaction id, bulk_date = its filing date.
    columns = ",\n".join(f'"{name}" {sql_type}' for name, sql_type in ACCOUNTS_COLUMNS.items())
    con.execute(f"CREATE TABLE IF NOT EXISTS bt_accounts (\n{columns})")
    return con


# --- Step 1: candidates ------------------------------------------------------------

def search_all(api: Api, status: str, start: date, end: date) -> list[dict]:
    """Every private limited company with `status`, incorporated start..end.

    The search cannot read past ~10,000 rows, so a date range with more hits is
    cut in two and each half searched on its own (and so on, as needed).
    """
    page = api.json("/advanced-search/companies", company_status=status, company_type="ltd",
                    incorporated_from=start.isoformat(), incorporated_to=end.isoformat(),
                    size=SEARCH_PAGE, start_index=0) or {}
    hits = page.get("hits", 0)
    if hits > SEARCH_WINDOW - SEARCH_PAGE and start < end:
        middle = start + (end - start) // 2
        return (search_all(api, status, start, middle)
                + search_all(api, status, middle + timedelta(days=1), end))
    items = list(page.get("items", []))
    while len(items) < hits:
        more = api.json("/advanced-search/companies", company_status=status, company_type="ltd",
                        incorporated_from=start.isoformat(), incorporated_to=end.isoformat(),
                        size=SEARCH_PAGE, start_index=len(items)) or {}
        if not more.get("items"):
            break
        items += more["items"]
    return items


def list_candidates(con, api: Api) -> int:
    """Save every insolvent private company (liquidation or administration).

    Only companies incorporated before the window ends can have failed in it.
    """
    now = datetime.now()
    total = 0
    for status in ("liquidation", "administration"):
        items = search_all(api, status, date(1856, 1, 1), WINDOW_END)
        rows = [(i["company_number"], i.get("company_status"), to_date(i.get("date_of_creation")), now)
                for i in items if i.get("company_number")]
        con.executemany("INSERT OR REPLACE INTO bt_candidate VALUES (?, ?, ?, ?)", rows)
        print(f"{status}: {len(rows):,} companies")
        total += len(rows)
    return total


# --- Step 2: sample --------------------------------------------------------------------

def insolvency_cases(data: dict | None) -> list[tuple]:
    """(case number, type, start date) per case. Practitioner names are dropped."""
    cases = []
    for case in (data or {}).get("cases", []):
        dates = [to_date(d.get("date")) for d in case.get("dates", []) if d.get("date")]
        cases.append((str(case.get("number", len(cases) + 1)), case.get("type"),
                      min(dates) if dates else None))
    return cases


def qualifying_start(cases: list[tuple]) -> date | None:
    """The insolvency start date if the company is a case, else None.

    The company's FIRST insolvency case (by date) must be an insolvent type and
    start inside the window. A company whose first case was e.g. a voluntary
    arrangement in 2015 was already in trouble long before, so it is left out.
    """
    dated = sorted((c for c in cases if c[2] is not None), key=lambda c: c[2])
    if not dated:
        return None
    _, case_type, start = dated[0]
    if case_type in CASE_TYPES and WINDOW_START <= start <= WINDOW_END:
        return start
    return None


def check_insolvency(con, api: Api, number: str) -> date | None:
    """Fetch (once) and store a candidate's insolvency cases; return its start date."""
    if not con.execute("SELECT 1 FROM bt_insolvency_checked WHERE company_number = ?",
                       [number]).fetchone():
        cases = insolvency_cases(api.json(f"/company/{number}/insolvency"))
        if cases:   # some companies in "liquidation" have no case on record
            con.executemany("INSERT OR REPLACE INTO bt_insolvency_case VALUES (?, ?, ?, ?)",
                            [(number, *case) for case in cases])
        con.execute("INSERT OR REPLACE INTO bt_insolvency_checked VALUES (?, ?)",
                    [number, datetime.now()])
    cases = con.execute("SELECT case_number, case_type, start_date FROM bt_insolvency_case "
                        "WHERE company_number = ?", [number]).fetchall()
    return qualifying_start(cases)


def pick_controls(api: Api, rng: random.Random, incorporated: date, reference: date,
                  taken: set, how_many: int, max_days: int = 40) -> list[dict]:
    """Active private companies incorporated in the same YEAR as the case.

    One random incorporation day at a time: a single day has at most a few
    thousand companies, so the whole day fits in one search call, and a random
    company of a random day is a fair draw for that year.
    """
    year = incorporated.year
    first, last = date(year, 1, 1), min(date(year, 12, 31), reference)
    if last < first:
        return []
    chosen = []
    for _ in range(max_days):
        day = first + timedelta(days=rng.randrange((last - first).days + 1))
        page = api.json("/advanced-search/companies", company_status="active", company_type="ltd",
                        incorporated_from=day.isoformat(), incorporated_to=day.isoformat(),
                        size=SEARCH_PAGE) or {}
        pool = [i for i in page.get("items", [])
                if i.get("company_number") and i["company_number"] not in taken]
        if pool:
            item = rng.choice(pool)
            taken.add(item["company_number"])
            chosen.append(item)
            if len(chosen) == how_many:
                break
    return chosen


def draw_sample(con, api: Api, n_cases: int, controls_per_case: int = 2, seed: int = 2026) -> None:
    """Add cases (and their controls) until the sample has `n_cases` cases."""
    rng = random.Random(seed)
    have = con.execute("SELECT count(*) FROM bt_sample WHERE grp = 'case'").fetchone()[0]
    taken = {n for (n,) in con.execute("SELECT company_number FROM bt_sample").fetchall()}
    candidates = con.execute(
        "SELECT company_number, incorporation_date FROM bt_candidate ORDER BY company_number"
    ).fetchall()
    rng.shuffle(candidates)   # the same seed gives the same order, so re-runs continue
    checked = 0
    for number, incorporated in candidates:
        if have >= n_cases:
            break
        if number in taken or incorporated is None:
            continue
        checked += 1
        start = check_insolvency(con, api, number)
        if start is None:
            continue
        controls = pick_controls(api, rng, incorporated, start, taken | {number}, controls_per_case)
        if len(controls) < controls_per_case:
            continue          # no comparable survivors found: leave this case out
        now = datetime.now()
        con.execute("INSERT INTO bt_sample VALUES (?, 'case', ?, NULL, ?, ?)",
                    [number, start, incorporated, now])
        for c in controls:
            con.execute("INSERT INTO bt_sample VALUES (?, 'control', ?, ?, ?, ?)",
                        [c["company_number"], start, number, to_date(c.get("date_of_creation")), now])
        taken |= {number, *(c["company_number"] for c in controls)}
        have += 1
        print(f"  case {have}/{n_cases}: insolvency from {start} (candidates checked: {checked})")
    print(f"Sample: {have} cases. Candidates checked this run: {checked}.")


# --- Step 3: fetch --------------------------------------------------------------------

def accounts_filings(api: Api, number: str) -> list[tuple]:
    """All full accounts filings (type AA) of a company, from its filing history."""
    rows, start = [], 0
    while True:
        page = api.json(f"/company/{number}/filing-history", category="accounts",
                        items_per_page=100, start_index=start)
        items = (page or {}).get("items", [])
        for it in items:
            if it.get("type") != "AA":      # AA01 etc. are other accounts forms
                continue
            rows.append((number, it.get("transaction_id"), to_date(it.get("date")),
                         to_date((it.get("description_values") or {}).get("made_up_date")),
                         it.get("description"), (it.get("links") or {}).get("document_metadata")))
        start += len(items)
        if not items or start >= (page or {}).get("total_count", 0):
            return rows


def choose_filing(filings: list[tuple], reference: date, lead_months: int) -> tuple | None:
    """The accounts a reader could have seen `lead_months` before `reference`.

    filings: (transaction_id, filing_date, made_up_date). The latest filing made
    public by the cut-off, if its year ended no more than MAX_AGE_MONTHS before
    the reference date. Like an auditor's cut-off: only evidence that existed on
    the date counts, never what was filed afterwards.
    """
    cutoff = months_before(reference, lead_months)
    oldest = months_before(reference, MAX_AGE_MONTHS)
    public = [f for f in filings if f[1] and f[1] <= cutoff and f[2]]
    if not public:
        return None
    latest = max(public, key=lambda f: (f[1], f[2]))
    return latest if latest[2] >= oldest else None


def fetch_company(con, api: Api, number: str, reference: date) -> None:
    """Filing history once, then the chosen accounts for each lead time."""
    if not con.execute("SELECT 1 FROM bt_filing_checked WHERE company_number = ?",
                       [number]).fetchone():
        rows = accounts_filings(api, number)
        if rows:    # a company may never have filed accounts (e.g. failed in year one)
            con.executemany("INSERT OR REPLACE INTO bt_filing VALUES (?, ?, ?, ?, ?, ?)", rows)
        con.execute("INSERT OR REPLACE INTO bt_filing_checked VALUES (?, ?)", [number, datetime.now()])

    filings = con.execute("SELECT transaction_id, filing_date, made_up_date, description, "
                          "document_metadata FROM bt_filing WHERE company_number = ?",
                          [number]).fetchall()
    wanted = {choose_filing(filings, reference, months) for months in LEAD_MONTHS} - {None}
    for transaction_id, filing_date, _, description, metadata_url in wanted:
        if con.execute("SELECT 1 FROM bt_document WHERE transaction_id = ?",
                       [transaction_id]).fetchone():
            continue
        if "dormant" in (description or ""):
            outcome = "dormant"        # not downloaded: no trade, the signs mean nothing
        else:
            outcome = fetch_document(con, api, number, transaction_id, filing_date, metadata_url)
        con.execute("INSERT OR REPLACE INTO bt_document VALUES (?, ?, ?)",
                    [transaction_id, outcome, datetime.now()])


def fetch_document(con, api: Api, number, transaction_id, filing_date, metadata_url) -> str:
    """Download and parse one filing's iXBRL; return what happened."""
    if not metadata_url:
        return "not_found"
    # The metadata lives on the document API's own host, so the full URL is used.
    response = api.get(metadata_url)
    metadata = response.json() if response is not None else None
    if not metadata:
        return "not_found"
    if "application/xhtml+xml" not in (metadata.get("resources") or {}):
        return "no_ixbrl"              # paper or PDF only: no figures to read
    content = api.download_ixbrl(metadata["links"]["document"])
    row = parse_ixbrl(content, source_name="") if content else None
    if row is None:
        return "no_figures"
    row.update(source_file=transaction_id, bulk_date=filing_date, company_number=number,
               company_name=None, loaded_at=datetime.now())
    names = list(ACCOUNTS_COLUMNS)
    con.execute(f"INSERT OR REPLACE INTO bt_accounts ({', '.join(names)}) "
                f"VALUES ({', '.join('?' for _ in names)})", [row.get(n) for n in names])
    return "parsed"


def fetch_all(con, api: Api) -> None:
    todo = con.execute("SELECT company_number, reference_date FROM bt_sample "
                       "ORDER BY grp, company_number").fetchall()
    for i, (number, reference) in enumerate(todo, 1):
        fetch_company(con, api, number, reference)
        if i % 25 == 0 or i == len(todo):
            print(f"  {i}/{len(todo)} companies, {api.calls} API calls so far")


# --- Step 4: evaluate ---------------------------------------------------------------

def chosen_accounts(con, lead_months: int) -> dict[str, tuple]:
    """company -> (transaction_id, outcome) of the filing used at this lead time.

    No entry = no accounts public in time ("no recent accounts").
    """
    filings: dict[str, list] = {}
    for number, *f in con.execute("SELECT company_number, transaction_id, filing_date, "
                                  "made_up_date FROM bt_filing").fetchall():
        filings.setdefault(number, []).append(tuple(f))
    outcomes = dict(con.execute("SELECT transaction_id, outcome FROM bt_document").fetchall())
    result = {}
    for number, reference in con.execute("SELECT company_number, reference_date FROM bt_sample").fetchall():
        f = choose_filing(filings.get(number, []), reference, lead_months)
        if f is not None:
            result[number] = (f[0], outcomes.get(f[0], "not_fetched"))
    return result


def flags_for(con, transaction_ids: list[str]) -> dict[str, dict]:
    """The four accounts signs, computed by the DAILY SQL itself.

    The chosen accounts are copied into a fresh in-memory database with the
    daily tables, and ratios.sql + early_warning.sql run on them unchanged. So
    the back-test tests exactly the rules the website uses, not a copy of them.
    """
    cursor = con.execute(
        "SELECT * FROM bt_accounts WHERE source_file IN (SELECT unnest(?::VARCHAR[]))",
        [transaction_ids])
    names = [d[0] for d in cursor.description]
    rows = [dict(zip(names, values)) for values in cursor.fetchall()]
    mem = get_connection(":memory:")
    save_accounts(mem, rows)
    create_views(mem)
    columns = ACCOUNTS_FLAGS + ["risk_points"]
    result = mem.execute(f"SELECT company_number, {', '.join(columns)} FROM v_early_warning").fetchall()
    mem.close()
    return {r[0]: dict(zip(columns, r[1:])) for r in result}


def evaluate(con, lead_months: int) -> list[dict]:
    """One row per (measure, group): how many were flagged, out of how many known."""
    sample = dict(con.execute("SELECT company_number, grp FROM bt_sample").fetchall())
    chosen = chosen_accounts(con, lead_months)
    parsed = [t for (t, outcome) in chosen.values() if outcome == "parsed"]
    flags = flags_for(con, parsed)

    table = []
    for grp in ("case", "control"):
        members = [n for n, g in sample.items() if g == grp]
        outcomes = [chosen[n][1] if n in chosen else "no_recent_accounts" for n in members]
        for outcome in ("parsed", "no_recent_accounts", "dormant", "no_ixbrl", "no_figures",
                        "not_found", "not_fetched"):
            table.append({"lead_months": lead_months, "group": grp, "measure": f"coverage: {outcome}",
                          "hits": outcomes.count(outcome), "known": len(members)})
        with_flags = [flags[n] for n in members if n in flags]
        for flag in ACCOUNTS_FLAGS:
            known = [f[flag] for f in with_flags if f[flag] is not None]
            table.append({"lead_months": lead_months, "group": grp, "measure": flag,
                          "hits": sum(known), "known": len(known)})
        counts = [sum(bool(f[flag]) for flag in ACCOUNTS_FLAGS) for f in with_flags]
        for label, test in (("signs on: 0", lambda c: c == 0), ("signs on: 1", lambda c: c == 1),
                            ("signs on: 2+", lambda c: c >= 2)):
            table.append({"lead_months": lead_months, "group": grp, "measure": label,
                          "hits": sum(test(c) for c in counts), "known": len(counts)})
        # The weighted score (stage D). Only the accounts signs exist here, so
        # 2+ points means "turned net liabilities" or "net assets halved".
        points = [f["risk_points"] for f in with_flags]
        table.append({"lead_months": lead_months, "group": grp, "measure": "points: 2+ (medium)",
                      "hits": sum(p >= 2 for p in points), "known": len(points)})
    for row in table:
        row["share"] = row["hits"] / row["known"] if row["known"] else None
        row["ci"] = wilson_interval(row["hits"], row["known"])
    return table


def print_table(table: list[dict]) -> None:
    def pct(row):
        if row["share"] is None:
            return "-".rjust(26)
        low, high = row["ci"]
        return f"{row['hits']:>5}/{row['known']:<5} {row['share']:6.1%} ({low:5.1%}-{high:5.1%})"
    by_measure = {}
    for row in table:
        by_measure.setdefault(row["measure"], {})[row["group"]] = row
    print(f"{'measure':<34} {'cases':>32}   {'controls':>32}")
    for measure, groups in by_measure.items():
        print(f"{measure:<34} {pct(groups['case']):>32}   {pct(groups['control']):>32}")


# --- Command line ---------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Back-test of the accounts warning signs.")
    steps = parser.add_subparsers(dest="step", required=True)
    steps.add_parser("candidates", help="list insolvent companies (about 60 API calls)")
    sample = steps.add_parser("sample", help="pick cases and matched controls")
    sample.add_argument("--cases", type=int, required=True, help="how many cases in total")
    sample.add_argument("--seed", type=int, default=2026, help="random seed (same seed = same sample)")
    steps.add_parser("fetch", help="filing history and accounts for the sample")
    steps.add_parser("evaluate", help="print the result tables")
    args = parser.parse_args()

    con = connect()
    if args.step == "evaluate":
        for months in LEAD_MONTHS:
            print(f"\nAccounts public at least {months} months before the insolvency:")
            print_table(evaluate(con, months))
        return
    api = Api(get_api_key())
    if args.step == "candidates":
        list_candidates(con, api)
    elif args.step == "sample":
        draw_sample(con, api, args.cases, seed=args.seed)
    elif args.step == "fetch":
        fetch_all(con, api)
    print(f"API calls this run: {api.calls}")


if __name__ == "__main__":
    main()
