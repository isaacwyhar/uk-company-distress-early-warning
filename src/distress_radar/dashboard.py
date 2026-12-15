"""Build the public dashboard: one self-contained HTML page.

Python does the numbers (SQL -> a small JSON summary); the page's own
JavaScript draws the charts from that JSON. The page needs no server and
loads nothing from other websites, so it can be opened straight from disk
or published as a static site (GitHub Pages).

Run it with:
    python -m distress_radar.dashboard                 # writes site/index.html
    python -m distress_radar.dashboard --out my.html
"""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from distress_radar.config import DB_PATH, PROJECT_ROOT
from distress_radar.db import load_into_memory
from distress_radar.ratios import create_views

TEMPLATE = Path(__file__).parent / "templates" / "dashboard.html"
DEFAULT_OUT = PROJECT_ROOT / "site" / "index.html"
PLACEHOLDER = "/*__DASHBOARD_DATA__*/null"

# How many companies the table on the page lists (riskiest first). The page
# stays small and fast; the full list is in the database.
TABLE_ROWS = 500

# Display names for the 11 warning signs, in the order they are explained on the page.
FLAG_COLUMNS = {
    "flag_turned_net_liabilities": "Turned net liabilities",
    "flag_net_liabilities": "Net liabilities",
    "flag_net_assets_halved": "Net assets halved",
    "flag_current_ratio_below_1": "Current ratio below 1",
    "flag_confirmation_statement_overdue": "Confirmation statement overdue",
    "flag_accounts_overdue": "Accounts overdue",
    "flag_insolvency_status": "Insolvency status",
    "flag_strike_off_proposal": "Proposal to strike off",
    "flag_last_accounts_filed_late": "Last accounts filed late",
    "flag_director_left": "Director left (12 months)",
    "flag_new_charge": "New charge (12 months)",
}

TOTALS_SQL = """
SELECT
    (SELECT count(*) FROM accounts_balance_sheet)                 AS accounts,
    (SELECT count(DISTINCT bulk_date) FROM accounts_balance_sheet) AS daily_files,
    (SELECT min(bulk_date) FROM accounts_balance_sheet)           AS first_file,
    (SELECT max(bulk_date) FROM accounts_balance_sheet)           AS latest_file,
    count(*)                                                      AS companies,
    count(*) FILTER (WHERE has_profile)                           AS with_profile,
    count(company_status)                                         AS with_status
FROM v_early_warning
"""

LEVELS_SQL = """
SELECT level, count(w.risk_level) AS companies
FROM unnest(['high', 'medium', 'low', 'none']) AS t(level)
LEFT JOIN v_early_warning AS w ON w.risk_level = t.level
GROUP BY level
ORDER BY list_position(['high', 'medium', 'low', 'none'], level)
"""

# count(flag) counts the rows where the flag could be checked (not NULL);
# count(*) FILTER (WHERE flag) counts the rows where it fired.
FLAGS_SQL = "SELECT " + ", ".join(
    f"count({col}) AS {col}_checked, count(*) FILTER (WHERE {col}) AS {col}_fired"
    for col in FLAG_COLUMNS
) + " FROM v_early_warning"

# Current ratio in bins 0.5 wide; everything at 10 or above in one "10+" bin.
CURRENT_RATIO_SQL = """
SELECT least(floor(current_ratio_capped * 2) / 2, 10) AS bin_start, count(*) AS companies
FROM v_latest_ratios
WHERE current_ratio_capped IS NOT NULL
GROUP BY bin_start
ORDER BY bin_start
"""

DAILY_SQL = """
SELECT bulk_date, count(*) AS accounts
FROM accounts_balance_sheet
GROUP BY bulk_date
ORDER BY bulk_date
"""

# Companies per level on each day the daily run saved warning levels.
# early_warning_history only stores a row when a company's score CHANGES,
# so a company's level on day D is its latest row on or before D.
# (Like a running balance: today's balance = the last movement up to today.)
TREND_SQL = """
WITH days AS (
    SELECT DISTINCT snapshot_date AS day FROM early_warning_history
),
level_on_day AS (
    SELECT d.day, h.risk_level
    FROM days AS d
    JOIN early_warning_history AS h ON h.snapshot_date <= d.day
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY d.day, h.company_number ORDER BY h.snapshot_date DESC
    ) = 1
)
SELECT
    day,
    count(*) FILTER (WHERE risk_level = 'high')   AS high,
    count(*) FILTER (WHERE risk_level = 'medium') AS medium,
    count(*) FILTER (WHERE risk_level = 'low')    AS low,
    count(*) FILTER (WHERE risk_level = 'none')   AS none,
    count(*)                                      AS companies
FROM level_on_day
GROUP BY day
ORDER BY day
"""

COMPANIES_SQL = """
SELECT
    company_number,
    company_name,
    risk_level,
    risk_points,
    red_flag_count,
    flags_known,
    flags_triggered,
    net_assets,
    current_ratio,
    period_end,
    company_status
FROM v_early_warning
WHERE risk_level IN ('high', 'medium')
-- Same order as the early-warning report: most points, best checked, most negative.
ORDER BY risk_points DESC, flags_known DESC, net_assets ASC NULLS LAST, company_number
LIMIT ?
"""


def _rows(con, sql: str, params=None) -> list[dict]:
    """Run SQL and return a list of {column: value} dicts."""
    cursor = con.execute(sql, params or [])
    names = [c[0] for c in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def build_data(con: duckdb.DuckDBPyConnection, table_rows: int = TABLE_ROWS) -> dict:
    """Everything the page shows, as plain numbers and text (JSON-ready)."""
    create_views(con)
    [totals] = _rows(con, TOTALS_SQL)
    [flag_counts] = _rows(con, FLAGS_SQL)
    flags = [
        {"flag": label,
         "checked": flag_counts[f"{col}_checked"],
         "fired": flag_counts[f"{col}_fired"]}
        for col, label in FLAG_COLUMNS.items()
    ]
    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "totals": totals,
        "levels": _rows(con, LEVELS_SQL),
        "flags": flags,
        "current_ratio": _rows(con, CURRENT_RATIO_SQL),
        "daily": _rows(con, DAILY_SQL),
        "trend": _rows(con, TREND_SQL),
        "companies": _rows(con, COMPANIES_SQL, [table_rows]),
        "table_limit": table_rows,
    }


def _to_json(value):
    """json.dumps helper: dates -> 'YYYY-MM-DD', DECIMAL -> float."""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return float(value)


def render(data: dict) -> str:
    """Put the data into the HTML template."""
    payload = json.dumps(data, default=_to_json, separators=(",", ":"))
    # A company name containing "</script>" must not end the script block
    # early, so escape every "<" (JSON reads \\u003c back as "<").
    payload = payload.replace("<", "\\u003c")
    template = TEMPLATE.read_text(encoding="utf-8")
    assert template.count(PLACEHOLDER) == 1, "template placeholder missing"
    return template.replace(PLACEHOLDER, payload)


def build(db_path: Path | str = DB_PATH, out: Path | str = DEFAULT_OUT) -> Path:
    """Read the database (read-only copy) and write the dashboard page."""
    con = load_into_memory(db_path)
    try:
        html = render(build_data(con))
    finally:
        con.close()
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the dashboard page.")
    parser.add_argument("--db", default=DB_PATH, help="database file (default: the project one)")
    parser.add_argument("--out", default=DEFAULT_OUT, help="where to write the page")
    args = parser.parse_args()
    out = build(args.db, args.out)
    print(f"Dashboard written to {out} ({out.stat().st_size / 1024:.0f} KB).")


if __name__ == "__main__":
    main()
