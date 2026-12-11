"""Export the data as Parquet files for a Power BI report (week 5).

Power BI cannot open a DuckDB file directly, but it reads Parquet files
natively (Get data > Parquet). This module writes a small "star schema":

    Lookup tables (one row per thing, describe it)   Fact tables (many rows, things that happened)
    ------------------------------------------------  ---------------------------------------------
    companies     one row per company (latest view)   accounts        every set of accounts parsed
    risk_levels   the 4 levels, in report order       warning_signs   each company x each of 7 signs
    refresh_info  one row: when and from what data    daily_levels    companies per level per day
                                                      status_changes  status changes seen so far

Like a chart of accounts (lookup) and a general ledger (facts): the report
joins them on company_number and risk_level.

Parquet keeps the column types (dates stay dates, money stays money), so
nothing needs to be re-typed in Power BI, unlike a CSV.

Run it with:
    python -m distress_radar.powerbi_export            # writes powerbi/data/*.parquet
    python -m distress_radar.powerbi_export --out my_folder
"""

import argparse
from pathlib import Path

import duckdb

from distress_radar.config import DB_PATH, PROJECT_ROOT
from distress_radar.dashboard import FLAG_COLUMNS, TREND_SQL
from distress_radar.db import load_into_memory
from distress_radar.ratios import create_views

DEFAULT_OUT = PROJECT_ROOT / "powerbi" / "data"

COMPANY_URL = "https://find-and-update.company-information.service.gov.uk/company/"

# Money as DECIMAL(18,2): exact pence, and a size every Parquet reader supports.
MONEY = "DECIMAL(18,2)"

COMPANIES_SQL = f"""
SELECT
    company_number,
    company_name,
    company_status,
    has_profile,
    profile_date,
    risk_level,
    red_flag_count,
    flags_known,
    flags_triggered,
    period_end                              AS latest_period_end,
    bulk_date                               AS latest_file_date,
    total_assets::{MONEY}                   AS total_assets,
    current_assets::{MONEY}                 AS current_assets,
    creditors_within_one_year::{MONEY}      AS creditors_within_one_year,
    net_current_assets::{MONEY}             AS net_current_assets,
    net_assets::{MONEY}                     AS net_assets,
    net_assets_prior::{MONEY}               AS net_assets_prior,
    cash::{MONEY}                           AS cash,
    current_ratio,
    cash_ratio,
    net_assets_change_pct,
    '{COMPANY_URL}' || company_number       AS companies_house_url
FROM v_early_warning
ORDER BY company_number
"""

RISK_LEVELS_SQL = """
SELECT * FROM (VALUES
    ('high',   1, 'High',   '3 or more warning signs, or an insolvency status'),
    ('medium', 2, 'Medium', '2 warning signs'),
    ('low',    3, 'Low',    '1 warning sign'),
    ('none',   4, 'None',   'no warning sign among those that could be checked')
) AS t(risk_level, sort_order, level_name, rule)
"""

REFRESH_INFO_SQL = """
SELECT
    current_localtimestamp()::TIMESTAMP(0)  AS exported_at,
    min(bulk_date)                          AS first_file_date,
    max(bulk_date)                          AS latest_file_date,
    count(DISTINCT bulk_date)               AS daily_files,
    count(*)                                AS accounts
FROM accounts_balance_sheet
"""

ACCOUNTS_SQL = f"""
SELECT
    company_number,
    bulk_date                               AS file_date,
    period_start,
    period_end,
    total_assets::{MONEY}                   AS total_assets,
    current_assets::{MONEY}                 AS current_assets,
    creditors_within_one_year::{MONEY}      AS creditors_within_one_year,
    net_current_assets::{MONEY}             AS net_current_assets,
    net_assets::{MONEY}                     AS net_assets,
    net_assets_prior::{MONEY}               AS net_assets_prior,
    cash::{MONEY}                           AS cash,
    current_ratio,
    cash_ratio,
    short_term_debt_to_assets,
    net_assets_change_pct,
    is_net_liabilities,
    is_net_current_liabilities
FROM v_accounts_ratios
ORDER BY company_number, period_end
"""

# One row per company and warning sign. "Unknown" = the sign could not be
# checked (e.g. no company record looked up yet), which is not the same as "No".
_SIGN_NAMES = ", ".join(
    f"('{col}', {i}, '{label}')" for i, (col, label) in enumerate(FLAG_COLUMNS.items(), start=1)
)
WARNING_SIGNS_SQL = f"""
WITH flags AS (
    SELECT company_number, {", ".join(FLAG_COLUMNS)} FROM v_early_warning
),
long AS (
    -- INCLUDE NULLS keeps the "could not be checked" rows (UNPIVOT drops them by default).
    SELECT * FROM flags
    UNPIVOT INCLUDE NULLS (fired FOR flag_column IN ({", ".join(FLAG_COLUMNS)}))
),
names AS (
    SELECT * FROM (VALUES {_SIGN_NAMES}) AS t(flag_column, sign_order, warning_sign)
)
SELECT
    long.company_number,
    names.warning_sign,
    names.sign_order,
    long.fired,
    CASE WHEN long.fired THEN 'Yes' WHEN NOT long.fired THEN 'No' ELSE 'Unknown' END AS result
FROM long
JOIN names USING (flag_column)
ORDER BY long.company_number, names.sign_order
"""

# The dashboard's trend (one column per level) turned into one row per day and level,
# which is the shape Power BI charts want (level goes in the legend).
DAILY_LEVELS_SQL = f"""
WITH trend AS ({TREND_SQL.strip()})
SELECT
    day,
    -- For a two-line date axis in Power BI ("9  10  11" over "Dec 2026"):
    -- put month_label then day_of_month on the axis and turn off
    -- "Concatenate labels". month sorts month_label in date order.
    dayofmonth(day)                     AS day_of_month,
    date_trunc('month', day)::DATE      AS month,
    strftime(day, '%b %Y')              AS month_label,
    risk_level,
    companies
FROM (SELECT day, high, medium, low, "none" FROM trend)
UNPIVOT (companies FOR risk_level IN (high, medium, low, "none"))
ORDER BY day, risk_level
"""

STATUS_CHANGES_SQL = "SELECT * FROM v_status_changes ORDER BY detected_on, company_number"

TABLES = {
    "companies": COMPANIES_SQL,
    "risk_levels": RISK_LEVELS_SQL,
    "refresh_info": REFRESH_INFO_SQL,
    "accounts": ACCOUNTS_SQL,
    "warning_signs": WARNING_SIGNS_SQL,
    "daily_levels": DAILY_LEVELS_SQL,
    "status_changes": STATUS_CHANGES_SQL,
}


def export(con: duckdb.DuckDBPyConnection, out: Path | str = DEFAULT_OUT) -> dict[str, int]:
    """Write one Parquet file per table into `out`; return the row count of each."""
    create_views(con)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    counts = {}
    for name, sql in TABLES.items():
        path = out / f"{name}.parquet"
        # COPY writes straight from DuckDB to the file; the path is quoted
        # by DuckDB itself ('' for a quote inside it).
        target = str(path).replace("'", "''")
        con.execute(f"COPY ({sql}) TO '{target}' (FORMAT parquet)")
        counts[name] = con.execute(f"SELECT count(*) FROM ({sql})").fetchall()[0][0]
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Export Parquet files for Power BI.")
    parser.add_argument("--db", default=DB_PATH, help="database file (default: the project one)")
    parser.add_argument("--out", default=DEFAULT_OUT, help="folder to write the files into")
    args = parser.parse_args()
    con = load_into_memory(args.db)
    try:
        counts = export(con, args.out)
    finally:
        con.close()
    print(f"Power BI files written to {Path(args.out)}:")
    for name, n in counts.items():
        print(f"  {name + '.parquet':<24} {n:>9,} rows")


if __name__ == "__main__":
    main()
