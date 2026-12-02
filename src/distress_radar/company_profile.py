"""Look up company profiles with the Companies House REST API.

Run it with:
    python -m distress_radar.company_profile 00021205 SC702592 12345

API facts (from the official spec):
- GET https://api.company-information.service.gov.uk/company/{company_number}
- Authentication: HTTP Basic, API key as the user name, empty password.
- 404 = no such company. 429 = too many requests (limit: 600 per 5 minutes).
"""

import argparse
import json
import time
from datetime import date

import requests

from distress_radar.config import get_api_key

API_BASE = "https://api.company-information.service.gov.uk"
SECONDS_BETWEEN_CALLS = 0.5  # 600 calls / 5 min = 1 call every 0.5 s


def normalise_company_number(raw: str) -> str:
    """Companies House numbers are always 8 characters.

    "21205" -> "00021205" (Excel often drops leading zeros!)
    " sc702592 " -> "SC702592"
    """
    number = raw.strip().upper()
    if number.isdigit():
        number = number.zfill(8)  # pad with zeros on the left to 8 digits
    return number


def fetch_company_profile(company_number: str, api_key: str, session=None,
                          max_retries: int = 3) -> dict | None:
    """Call the API and return the profile as a dict, or None if not found.

    `session` lets tests pass in a fake object instead of the real internet.
    """
    session = session or requests.Session()
    url = f"{API_BASE}/company/{normalise_company_number(company_number)}"

    for attempt in range(max_retries + 1):
        # auth=(key, "") sends HTTP Basic auth: user name = key, password = empty.
        response = session.get(url, auth=(api_key, ""), timeout=30)

        if response.status_code == 404:
            return None
        if response.status_code == 429 and attempt < max_retries:
            # Rate limited: wait as long as the server asks (default 60 s), then retry.
            wait = int(response.headers.get("Retry-After", 60))
            print(f"  rate limited, waiting {wait}s...")
            time.sleep(wait)
            continue
        response.raise_for_status()  # 401 (bad key), 500, etc. -> clear error
        return response.json()

    raise RuntimeError(f"Still rate limited after {max_retries} retries: {company_number}")


def extract_profile_fields(profile: dict) -> dict:
    """Keep the fields we need, flattened into one row.

    The JSON is nested, like folders:
        {"company_status": "active",
         "accounts": {"overdue": false, "next_accounts": {"overdue": false, "due_on": "..."}},
         "confirmation_statement": {"overdue": true, "next_due": "..."}}
    `.get(key, {})` returns an empty dict when a section is missing, so a
    company without e.g. a confirmation_statement section does not crash us.
    """
    accounts = profile.get("accounts", {})
    next_accounts = accounts.get("next_accounts", {})
    last_accounts = accounts.get("last_accounts", {})
    confirmation = profile.get("confirmation_statement", {})

    def first_present(*values):
        """First value that is not None (new field first, deprecated one as fallback)."""
        return next((v for v in values if v is not None), None)

    def to_date(value):
        return date.fromisoformat(value) if value else None

    return {
        "company_number": profile.get("company_number"),
        "company_name": profile.get("company_name"),
        "company_status": profile.get("company_status"),            # active, liquidation, ...
        "company_status_detail": profile.get("company_status_detail"),
        "accounts_overdue": first_present(next_accounts.get("overdue"), accounts.get("overdue")),
        "accounts_next_due": to_date(first_present(next_accounts.get("due_on"), accounts.get("next_due"))),
        "last_accounts_made_up_to": to_date(first_present(last_accounts.get("period_end_on"),
                                                          last_accounts.get("made_up_to"))),
        "confirmation_statement_overdue": confirmation.get("overdue"),
        "confirmation_statement_next_due": to_date(confirmation.get("next_due")),
        "has_insolvency_history": profile.get("has_insolvency_history"),
        "date_of_cessation": to_date(profile.get("date_of_cessation")),
        # Keep the full original answer too, so later steps can use other fields
        # without calling the API again.
        "raw_json": json.dumps(profile),
    }


def fetch_profiles(company_numbers: list[str], api_key: str, session=None) -> tuple[list[dict], list[str]]:
    """Fetch several companies politely (with a pause between calls)."""
    session = session or requests.Session()
    rows, not_found = [], []
    for i, number in enumerate(company_numbers):
        if i > 0:
            time.sleep(SECONDS_BETWEEN_CALLS)
        profile = fetch_company_profile(number, api_key, session=session)
        if profile is None:
            not_found.append(normalise_company_number(number))
        else:
            rows.append(extract_profile_fields(profile))
    return rows, not_found


def main() -> None:
    # Imported here so this module's functions work even without a database.
    from distress_radar.db import get_connection, save_company_profiles

    parser = argparse.ArgumentParser(description="Fetch company profiles into DuckDB.")
    parser.add_argument("company_numbers", nargs="+", help="one or more company numbers")
    args = parser.parse_args()

    rows, not_found = fetch_profiles(args.company_numbers, get_api_key())

    con = get_connection()
    save_company_profiles(con, rows)
    for row in rows:
        print(f"{row['company_number']}  {row['company_name']}: status={row['company_status']}, "
              f"accounts overdue={row['accounts_overdue']}, "
              f"confirmation statement overdue={row['confirmation_statement_overdue']}")
    for number in not_found:
        print(f"{number}: not found")
    con.close()


if __name__ == "__main__":
    main()
