"""Back-test of the register signs from dated filing history (stage D, step 3).

The first back-test (backtest.py) tested the four ACCOUNTS signs. The live
score also has three signs from the company register: accounts overdue,
confirmation statement overdue and a proposal to strike off. Their past state is
not kept by Companies House, but every company's filing history is, with dates.
So the state on any past day can be rebuilt, like rolling a ledger back to a
cut-off date: what had been filed by then, and what was due but missing.

It also measures a few register events that are not in the live score yet
(late filing, new charges, directors leaving, ...), to see if they are worth
adding.

Same sample as backtest.py (data/processed/backtest.duckdb). Run it with:
    python -m distress_radar.backtest_register fetch      # about 1 API call per company
    python -m distress_radar.backtest_register evaluate   # the result tables

Only the filing type, its code and its dates are stored. The filing history also
names directors and people with significant control: those fields are never kept.
"""

import argparse
from datetime import date, datetime, timedelta

from distress_radar.backtest import (Api, LEAD_MONTHS, connect, months_before,
                                     print_table, to_date, wilson_interval)
from distress_radar.config import get_api_key

# Months before the cut-off in which a recent event counts ("in the last year").
RECENT_MONTHS = 12

# The signs and events measured, in the order the tables show them.
REGISTER_SIGNS = [
    # Rebuilt versions of the three live signs.
    "accounts_overdue",
    "confirmation_statement_overdue",
    "strike_off_proposal",
    # Candidates for new signs.
    "last_accounts_filed_late",
    "earlier_strike_off_notice",
    "voluntary_strike_off",
    "new_charge",
    "director_left",
    "office_moved",
    "year_end_changed",
]


def create_tables(con) -> None:
    con.execute("""
        CREATE TABLE IF NOT EXISTS bt_event (            -- every filing, type and dates only
            company_number VARCHAR,
            transaction_id VARCHAR PRIMARY KEY,
            filing_date DATE,                           -- when it reached the register
            category VARCHAR,                           -- e.g. gazette, officers, mortgage
            type VARCHAR,                               -- form code, e.g. GAZ1, TM01, MR01
            description VARCHAR,                        -- a fixed code, e.g. gazette-notice-compulsory
            made_up_date DATE,                          -- accounts / confirmation statement date
            new_date DATE)""")                          # AA01: the new year end
    con.execute("""
        CREATE TABLE IF NOT EXISTS bt_event_checked (
            company_number VARCHAR PRIMARY KEY,
            checked_at TIMESTAMP)""")


# --- Fetch ------------------------------------------------------------------------------

def filing_events(api: Api, number: str) -> list[tuple]:
    """Every filing of a company: type and dates only, never names or addresses."""
    rows, start = [], 0
    while True:
        page = api.json(f"/company/{number}/filing-history", items_per_page=100, start_index=start)
        items = (page or {}).get("items", [])
        for it in items:
            values = it.get("description_values") or {}
            rows.append((number, it.get("transaction_id"), to_date(it.get("date")),
                         it.get("category"), it.get("type"), it.get("description"),
                         to_date(values.get("made_up_date")), to_date(values.get("new_date"))))
        start += len(items)
        if not items or start >= (page or {}).get("total_count", 0):
            return rows


def fetch_events(con, api: Api) -> None:
    create_tables(con)
    todo = [n for (n,) in con.execute(
        "SELECT company_number FROM bt_sample WHERE company_number NOT IN "
        "(SELECT company_number FROM bt_event_checked) ORDER BY grp, company_number").fetchall()]
    for i, number in enumerate(todo, 1):
        rows = filing_events(api, number)
        if rows:
            con.executemany("INSERT OR REPLACE INTO bt_event VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        con.execute("INSERT OR REPLACE INTO bt_event_checked VALUES (?, ?)", [number, datetime.now()])
        if i % 100 == 0 or i == len(todo):
            print(f"  {i}/{len(todo)} companies, {api.calls} API calls so far")


# --- The signs on a past day ---------------------------------------------------------------

def months_after(day: date, months: int) -> date:
    return months_before(day, -months)


def accounts_due(events: list[dict], incorporated: date, cutoff: date) -> date:
    """When the next accounts were due, as the register stood on the cut-off.

    Private companies: 9 months after the year end; the first accounts 21 months
    after incorporation. A change of year end (form AA01) moves the next year end.
    Shortened-period and extension rules are left out: this is an estimate.
    """
    accounts = [e for e in events if e["type"] == "AA" and e["made_up_date"]]
    changes = [e for e in events if e["type"] == "AA01" and e["new_date"]]
    if accounts:
        last = max(accounts, key=lambda e: e["made_up_date"])
        later_changes = [c for c in changes if c["filing_date"] >= last["filing_date"]]
        if later_changes:
            year_end = max(later_changes, key=lambda c: c["filing_date"])["new_date"]
        else:
            year_end = months_after(last["made_up_date"], 12)
        return months_after(year_end, 9)
    if changes:
        return months_after(max(changes, key=lambda c: c["filing_date"])["new_date"], 9)
    return months_after(incorporated, 21)


def register_signs(events: list[dict], incorporated: date | None, cutoff: date) -> dict:
    """The register signs on the cut-off date, from filings made by then.

    events: dicts with filing_date, category, type, description, made_up_date, new_date.
    A sign is None when it cannot be judged (incorporation date unknown, or the
    company did not exist yet).
    """
    if incorporated is None or incorporated > cutoff:
        return {sign: None for sign in REGISTER_SIGNS}
    known = [e for e in events if e["filing_date"] and e["filing_date"] <= cutoff]
    recent_from = months_before(cutoff, RECENT_MONTHS)
    recent = [e for e in known if e["filing_date"] > recent_from]

    def recent_type(*types):
        return any(e["type"] in types for e in recent)

    # Confirmation statement (annual return before mid-2016): due 12 months
    # after the last one's date (or incorporation), plus 14 days.
    statements = [e["made_up_date"] for e in known
                  if e["type"] in ("CS01", "AR01") and e["made_up_date"]]
    statement_due = months_after(max(statements, default=incorporated), 12) + timedelta(days=14)

    # Compulsory strike-off: the first Gazette notice (GAZ1, "compulsory"), not
    # yet discontinued (DISS40) by the cut-off, and from the last 12 months.
    # The API spells it two ways (compulsory / compulsary): "compuls" covers both.
    compulsory = sorted(e["filing_date"] for e in known
                        if e["type"] == "GAZ1" and "compuls" in (e["description"] or ""))
    ended = [e["filing_date"] for e in known if e["type"] == "DISS40"]
    latest_notice = compulsory[-1] if compulsory else None
    proposal = (latest_notice is not None and latest_notice > recent_from
                and not any(d >= latest_notice for d in ended))

    # Was the last accounts filing itself late?
    accounts = sorted((e for e in known if e["type"] == "AA" and e["made_up_date"]),
                      key=lambda e: e["filing_date"])
    late = None
    if accounts:
        last = accounts[-1]
        due = months_after(last["made_up_date"], 9)
        if len(accounts) == 1:      # first accounts: 21 months from incorporation at the earliest
            due = max(due, months_after(incorporated, 21))
        late = last["filing_date"] > due

    return {
        "accounts_overdue": accounts_due(known, incorporated, cutoff) < cutoff,
        "confirmation_statement_overdue": statement_due < cutoff,
        "strike_off_proposal": proposal,
        "last_accounts_filed_late": late,
        # Any compulsory strike-off notice in the 5 years before (history of not filing).
        "earlier_strike_off_notice": any(d > months_before(cutoff, 60) for d in compulsory),
        # The directors asked to close the company themselves (form DS01).
        "voluntary_strike_off": recent_type("DS01"),
        "new_charge": recent_type("MR01"),           # a lender took security
        "director_left": recent_type("TM01"),
        "office_moved": recent_type("AD01"),
        "year_end_changed": recent_type("AA01"),
    }


# --- Evaluate ------------------------------------------------------------------------------

def signs_by_company(con, lead_months: int) -> dict[str, dict]:
    events: dict[str, list] = {}
    names = ["filing_date", "category", "type", "description", "made_up_date", "new_date"]
    for number, *values in con.execute(
            f"SELECT company_number, {', '.join(names)} FROM bt_event").fetchall():
        events.setdefault(number, []).append(dict(zip(names, values)))
    checked = {n for (n,) in con.execute("SELECT company_number FROM bt_event_checked").fetchall()}
    result = {}
    for number, incorporated, reference in con.execute(
            "SELECT company_number, incorporation_date, reference_date FROM bt_sample").fetchall():
        if number in checked:
            result[number] = register_signs(events.get(number, []), incorporated,
                                            months_before(reference, lead_months))
    return result


def evaluate_register(con, lead_months: int) -> list[dict]:
    """One row per (sign, group): how many had it, out of how many known."""
    sample = dict(con.execute("SELECT company_number, grp FROM bt_sample").fetchall())
    signs = signs_by_company(con, lead_months)
    table = []
    for grp in ("case", "control"):
        members = [signs[n] for n, g in sample.items() if g == grp and n in signs]
        for sign in REGISTER_SIGNS:
            known = [s[sign] for s in members if s[sign] is not None]
            table.append({"lead_months": lead_months, "group": grp, "measure": sign,
                          "hits": sum(known), "known": len(known)})
    for row in table:
        row["share"] = row["hits"] / row["known"] if row["known"] else None
        row["ci"] = wilson_interval(row["hits"], row["known"])
    return table


def main() -> None:
    parser = argparse.ArgumentParser(description="Back-test of the register signs.")
    steps = parser.add_subparsers(dest="step", required=True)
    steps.add_parser("fetch", help="full filing history of every sample company")
    steps.add_parser("evaluate", help="print the result tables")
    args = parser.parse_args()

    con = connect()
    create_tables(con)
    if args.step == "evaluate":
        for months in LEAD_MONTHS:
            print(f"\nRegister as it stood {months} months before the insolvency:")
            print_table(evaluate_register(con, months))
        return
    api = Api(get_api_key())
    fetch_events(con, api)
    print(f"API calls this run: {api.calls}")


if __name__ == "__main__":
    main()
