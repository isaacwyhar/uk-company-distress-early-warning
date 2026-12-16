"""Create the financial-ratio views and print a quick overview.

The ratio logic itself lives in sql/ratios.sql, so it can be read (and
reused in a notebook or DuckDB's own command line) without any Python.

Run it with:
    python -m distress_radar.ratios
"""

from pathlib import Path

import duckdb

from distress_radar.db import (
    create_accounts_table,
    create_company_profile_table,
    create_filing_history_tables,
    create_snapshot_table,
    create_warning_history_table,
    get_connection,
)

SQL_DIR = Path(__file__).parent / "sql"
# Run in this order: each file builds on views made by the one before.
SQL_FILES = ["ratios.sql", "company_risk.sql", "early_warning.sql", "status_changes.sql"]


def create_views(con: duckdb.DuckDBPyConnection) -> None:
    """(Re)create all analysis views. Safe to run any number of times."""
    # Views need their source tables to exist, even if still empty.
    create_accounts_table(con)
    create_company_profile_table(con)
    create_filing_history_tables(con)
    create_snapshot_table(con)
    create_warning_history_table(con)
    for name in SQL_FILES:
        con.execute((SQL_DIR / name).read_text(encoding="utf-8"))


# Plain SQL, readable on its own: one row of headline counts.
OVERVIEW_SQL = """
SELECT
    count(*)                                               AS companies,
    count(current_ratio)                                   AS with_current_ratio,
    count(*) FILTER (WHERE current_ratio < 1)              AS current_ratio_below_1,
    count(*) FILTER (WHERE is_net_liabilities)             AS net_liabilities,
    count(*) FILTER (WHERE turned_net_liabilities)         AS turned_net_liabilities,
    median(current_ratio)                                  AS median_current_ratio
FROM v_latest_ratios
"""


def main() -> None:
    con = get_connection()
    create_views(con)
    print("Overview (latest accounts per company):")
    print(con.sql(OVERVIEW_SQL))
    con.close()


if __name__ == "__main__":
    main()
