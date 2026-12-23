"""Look up the filing history of the riskier companies (stage D, step 3).

Two warning signs come from a company's recent filings, not from its accounts
or its profile: a director left (form TM01) and a lender registered a new charge
(form MR01). In the back-test both made insolvency about 3 times as likely,
also a year ahead. The daily data has no filing history, so it is looked up
here with the REST API, one call per company (the newest 100 filings).

Calls are limited, so only companies that already score at least 1 point are
looked up, highest score first, each one again after 30 days. Companies with no
other sign are not looked up: for them the two signs stay unknown.

Run it with:
    python -m distress_radar.filing_history --from-db 4500
    python -m distress_radar.filing_history 00021205 SC702592

Only the form type, its code and its date are stored. The filing history also
names directors and owners and gives addresses: those are never kept.
"""

import argparse
import time
from datetime import date, timedelta

import requests

from distress_radar.company_profile import API_BASE, SECONDS_BETWEEN_CALLS, normalise_company_number
from distress_radar.config import get_api_key

# The form types kept: the two live signs, plus a few the back-test found
# useful, so they can be tested later without calling the API again.
KEEP_TYPES = {
    "TM01",     # a director's appointment ended
    "MR01",     # a charge (security for a loan) was registered
    "MR04",     # a charge was satisfied (repaid)
    "AD01",     # registered office moved
    "AA01",     # accounting year end changed
    "GAZ1",     # first Gazette notice of a strike-off
    "DISS40",   # strike-off discontinued
    "DS01",     # the directors applied to strike the company off
}
# Older filings are not needed: the signs look back 12 months.
KEEP_MONTHS = 24
DEFAULT_MAX_AGE_DAYS = 30


def fetch_filing_page(company_number: str, api_key: str, session=None,
                      max_retries: int = 3) -> dict | None:
    """The newest 100 filings of a company, or None if it is not found."""
    session = session or requests.Session()
    url = f"{API_BASE}/company/{normalise_company_number(company_number)}/filing-history"
    for attempt in range(max_retries + 1):
        response = session.get(url, params={"items_per_page": 100}, auth=(api_key, ""), timeout=30)
        if response.status_code == 404:
            return None
        if response.status_code == 429 and attempt < max_retries:
            wait = int(response.headers.get("Retry-After", 60))
            print(f"  rate limited, waiting {wait}s...")
            time.sleep(wait)
            continue
        response.raise_for_status()
        return response.json()
    raise RuntimeError(f"Still rate limited after {max_retries} retries: {company_number}")


def extract_events(company_number: str, page: dict | None, today: date) -> tuple[list[dict], int]:
    """Keep the useful filings of the last KEEP_MONTHS: type, code and date only.

    Returns (events, filings read). Fields such as officer_name or new_address
    in description_values are never read, so they cannot be stored by mistake.
    """
    items = (page or {}).get("items", [])
    oldest = today - timedelta(days=round(KEEP_MONTHS * 30.44))
    events = []
    for it in items:
        filed = date.fromisoformat(it["date"]) if it.get("date") else None
        if it.get("type") in KEEP_TYPES and filed and filed >= oldest and it.get("transaction_id"):
            events.append({"company_number": company_number, "transaction_id": it["transaction_id"],
                           "filing_date": filed, "type": it["type"],
                           "description": it.get("description")})
    return events, len(items)


# Riskiest first: highest score, then never looked up, then the oldest lookup.
# risk_points >= 1: the company has at least one other sign (see the docstring).
TO_LOOK_UP_SQL = """
SELECT w.company_number
FROM v_early_warning AS w
LEFT JOIN filing_history_checked AS c USING (company_number)
WHERE w.risk_points >= 1
  AND (c.checked_on IS NULL OR c.checked_on < ?)
ORDER BY w.risk_points DESC, c.checked_on ASC NULLS FIRST, w.company_number
LIMIT ?
"""


def companies_to_look_up(con, limit: int, max_age_days: int = DEFAULT_MAX_AGE_DAYS,
                         today: date | None = None) -> list[str]:
    cutoff = (today or date.today()) - timedelta(days=max_age_days)
    return [row[0] for row in con.execute(TO_LOOK_UP_SQL, [cutoff, limit]).fetchall()]


def look_up(con, numbers: list[str], api_key: str, session=None, today: date | None = None,
            pause: float = SECONDS_BETWEEN_CALLS) -> dict:
    """Look up and save each company; one failure does not stop the others.

    A rejected API key (401/403) still stops everything: every call would fail.
    """
    from distress_radar.db import save_filing_history
    session = session or requests.Session()
    today = today or date.today()
    counts = {"looked_up": 0, "events": 0, "not_found": 0, "failed": 0}
    for i, number in enumerate(numbers):
        if i > 0 and pause:
            time.sleep(pause)
        number = normalise_company_number(number)
        try:
            page = fetch_filing_page(number, api_key, session=session)
        except requests.HTTPError as error:
            if error.response is not None and error.response.status_code in (401, 403):
                raise
            counts["failed"] += 1
            continue
        except (requests.ConnectionError, requests.Timeout, RuntimeError):
            counts["failed"] += 1
            continue
        if page is None:
            counts["not_found"] += 1
            continue
        events, seen = extract_events(number, page, today)
        save_filing_history(con, number, events, seen, today)
        counts["looked_up"] += 1
        counts["events"] += len(events)
        if (i + 1) % 250 == 0:
            print(f"  {i + 1}/{len(numbers)} companies")
    return counts


def main() -> None:
    from distress_radar.db import get_connection
    from distress_radar.ratios import create_views

    parser = argparse.ArgumentParser(description="Look up filing histories into DuckDB.")
    parser.add_argument("company_numbers", nargs="*", help="one or more company numbers")
    parser.add_argument("--from-db", type=int, metavar="N",
                        help="look up the N riskiest companies not looked up in the last 30 days")
    parser.add_argument("--max-age", type=int, default=DEFAULT_MAX_AGE_DAYS, metavar="DAYS",
                        help=f"with --from-db: look up again after this many days (default {DEFAULT_MAX_AGE_DAYS})")
    args = parser.parse_args()

    con = get_connection()
    create_views(con)
    numbers = list(args.company_numbers)
    if args.from_db:
        numbers += companies_to_look_up(con, args.from_db, args.max_age)
    if not numbers:
        parser.error("give company numbers or --from-db N")
    print(f"Looking up {len(numbers):,} filing histories "
          f"(~{len(numbers) * SECONDS_BETWEEN_CALLS / 60:.0f} min)...")
    counts = look_up(con, numbers, get_api_key())
    con.close()
    print(f"Done: {counts['looked_up']:,} looked up, {counts['events']:,} events kept, "
          f"{counts['not_found']:,} not found, {counts['failed']:,} failed.")


if __name__ == "__main__":
    main()
