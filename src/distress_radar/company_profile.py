"""Look up company profiles with the Companies House REST API.

Run it with:
    python -m distress_radar.company_profile 00021205 SC702592 12345
    python -m distress_radar.company_profile --from-db 300   # 300 riskiest without a profile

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

from distress_radar.company_numbers import clean_company_number
from distress_radar.config import get_api_key

API_BASE = "https://api.company-information.service.gov.uk"
SECONDS_BETWEEN_CALLS = 0.5  # 600 calls / 5 min = 1 call every 0.5 s


def normalise_company_number(raw: str) -> str:
    """Companies House numbers are always 8 characters.

    "21205" -> "00021205" (Excel often drops leading zeros!)
    " sc702592 " -> "SC702592"
    """
    # Same rule as the accounts parser; anything unrecognisable is passed
    # through as typed, and the API will answer "not found".
    return clean_company_number(raw) or raw.strip().upper()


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


# Companies with accounts but no profile yet, riskiest first, so that a
# limited number of API calls is spent where it matters most.
# (DESC NULLS LAST = TRUE first, then FALSE, unknowns at the end.)
MISSING_PROFILES_SQL = """
SELECT company_number
FROM v_company_risk
WHERE NOT has_profile
ORDER BY turned_net_liabilities DESC NULLS LAST,
         is_net_liabilities     DESC NULLS LAST,
         current_ratio          ASC  NULLS LAST,
         company_number
LIMIT ?
"""

BATCH_SIZE = 50  # save every 50 companies, so an interruption loses little


def companies_missing_profiles(con, limit: int) -> list[str]:
    """Company numbers from the accounts that have no profile yet."""
    return [row[0] for row in con.execute(MISSING_PROFILES_SQL, [limit]).fetchall()]


def main() -> None:
    # Imported here so this module's functions work even without a database.
    from distress_radar.db import get_connection, save_company_profiles
    from distress_radar.ratios import create_views

    parser = argparse.ArgumentParser(description="Fetch company profiles into DuckDB.")
    parser.add_argument("company_numbers", nargs="*", help="one or more company numbers")
    parser.add_argument("--from-db", type=int, metavar="N",
                        help="fetch N companies from the accounts that have no profile yet")
    args = parser.parse_args()

    numbers = list(args.company_numbers)
    if args.from_db:
        con = get_connection()
        create_views(con)
        numbers += companies_missing_profiles(con, args.from_db)
        con.close()
    if not numbers:
        parser.error("give company numbers or --from-db N")

    api_key = get_api_key()
    print(f"Fetching {len(numbers)} profiles (~{len(numbers) * SECONDS_BETWEEN_CALLS / 60:.0f} min)...")
    saved, all_not_found = 0, []
    for start in range(0, len(numbers), BATCH_SIZE):
        batch = numbers[start:start + BATCH_SIZE]
        rows, not_found = fetch_profiles(batch, api_key)
        con = get_connection()
        saved += save_company_profiles(con, rows)
        con.close()
        all_not_found += not_found
        if len(numbers) <= 20:  # few companies: show each one
            for row in rows:
                print(f"{row['company_number']}  {row['company_name']}: status={row['company_status']}, "
                      f"accounts overdue={row['accounts_overdue']}, "
                      f"confirmation statement overdue={row['confirmation_statement_overdue']}")
        else:
            print(f"  ...{min(start + BATCH_SIZE, len(numbers))}/{len(numbers)} done")

    for number in all_not_found:
        print(f"{number}: not found")
    print(f"Saved {saved} profiles.")


if __name__ == "__main__":
    main()
