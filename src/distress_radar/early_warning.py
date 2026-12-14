"""Print the early-warning report: how many companies per risk level,
and the highest-scoring companies with the reasons.

The scoring rules live in sql/early_warning.sql.

Run it with:
    python -m distress_radar.early_warning            # top 20
    python -m distress_radar.early_warning --top 50
"""

import argparse

from distress_radar.db import get_connection
from distress_radar.ratios import create_views

LEVEL_SUMMARY_SQL = """
SELECT
    risk_level,
    count(*)                                  AS companies,
    count(*) FILTER (WHERE has_profile)       AS with_profile,
    count(company_status)                     AS with_status,
    round(avg(flags_known), 1)                AS avg_flags_checked
FROM v_early_warning
GROUP BY risk_level
-- Fixed order high -> none (alphabetical order would put "high" next to "low").
ORDER BY list_position(['high', 'medium', 'low', 'none'], risk_level)
"""

TOP_SQL = """
SELECT
    company_number,
    left(coalesce(company_name, '(profile not fetched)'), 30) AS name,
    risk_points                                                AS points,
    red_flag_count || '/' || flags_known                       AS flags,
    risk_level,
    flags_triggered
FROM v_early_warning
WHERE red_flag_count > 0
-- Most points first; among equals, the more fully checked company first,
-- then the largest negative net assets.
ORDER BY risk_points DESC, flags_known DESC, net_assets ASC NULLS LAST
LIMIT ?
"""


def print_query(con, sql: str, params=None) -> None:
    """Print a query result as a simple aligned table."""
    cursor = con.execute(sql, params or [])
    columns = [c[0] for c in cursor.description]
    rows = [[("" if v is None else str(v)) for v in row] for row in cursor.fetchall()]
    widths = [max(len(col), *(len(r[i]) for r in rows)) if rows else len(col)
              for i, col in enumerate(columns)]
    print("  ".join(col.ljust(w) for col, w in zip(columns, widths)))
    print("  ".join("-" * w for w in widths))
    for row in rows:
        print("  ".join(v.ljust(w) for v, w in zip(row, widths)))


def main() -> None:
    parser = argparse.ArgumentParser(description="Early-warning report.")
    parser.add_argument("--top", type=int, default=20, help="how many companies to list")
    args = parser.parse_args()

    con = get_connection()
    create_views(con)
    print("Companies by risk level:\n")
    print_query(con, LEVEL_SUMMARY_SQL)
    print(f"\nTop {args.top} by red flags (flags = triggered/checked):\n")
    print_query(con, TOP_SQL, [args.top])
    con.close()


if __name__ == "__main__":
    main()
