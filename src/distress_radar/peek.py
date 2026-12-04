"""Look inside the database without writing SQL.

Run it with:
    python -m distress_radar.peek                       # list all tables and views
    python -m distress_radar.peek v_early_warning       # first 10 rows of one
    python -m distress_radar.peek v_early_warning --limit 5 --columns company_number,flags_triggered
"""

import argparse

from distress_radar.db import get_connection
from distress_radar.ratios import create_views

# information_schema is DuckDB's own "table of contents": one row per table/view.
LIST_SQL = """
SELECT table_name AS name,
       CASE table_type WHEN 'BASE TABLE' THEN 'table (stores data)'
                       ELSE 'view (calculated)' END AS kind
FROM information_schema.tables
ORDER BY table_type, table_name
"""


def list_objects(con) -> list[str]:
    return [row[0] for row in con.execute(LIST_SQL).fetchall()]


def main() -> None:
    parser = argparse.ArgumentParser(description="Look inside the DuckDB database.")
    parser.add_argument("name", nargs="?", help="table or view to show (omit to list them all)")
    parser.add_argument("--limit", type=int, default=10, help="how many rows (default 10)")
    parser.add_argument("--columns", help="comma-separated column names (default: all)")
    args = parser.parse_args()

    con = get_connection()
    create_views(con)

    if args.name is None:
        print(con.sql(LIST_SQL))
        return
    if args.name not in list_objects(con):
        parser.error(f"no table or view called {args.name!r}; run without a name to list them")

    columns = "*"
    if args.columns:
        # Quote each name so only real column names are accepted by DuckDB.
        columns = ", ".join(f'"{c.strip()}"' for c in args.columns.split(","))
    # fetchall() reads the result completely, so the connection is free again.
    total = con.execute(f'SELECT count(*) FROM "{args.name}"').fetchall()[0][0]
    print(f"{args.name}: {total:,} rows, showing {min(args.limit, total)}")
    # max_width lets wide tables use the whole terminal before hiding columns.
    con.sql(f'SELECT {columns} FROM "{args.name}" LIMIT {int(args.limit)}').show(max_width=250)
    con.close()


if __name__ == "__main__":
    main()
