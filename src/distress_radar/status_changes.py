"""Track company status changes, and remember each day's warning levels.

The status-change logic lives in sql/status_changes.sql (view v_status_changes).

Run it with:
    python -m distress_radar.status_changes            # show detected changes
    python -m distress_radar.status_changes --record   # also save today's warning levels
"""

import argparse
from datetime import date

import duckdb

from distress_radar.db import get_connection
from distress_radar.early_warning import print_query
from distress_radar.ratios import create_views

# Save today's score only for companies whose score differs from their most
# recent saved one (or that have none yet). Unchanged companies need no row:
# their latest older row still describes them.
RECORD_SQL = """
INSERT INTO early_warning_history
    (snapshot_date, company_number, risk_level, red_flag_count, risk_points, flags_known, flags_triggered)
SELECT
    $day,
    w.company_number,
    w.risk_level,
    w.red_flag_count,
    w.risk_points,
    w.flags_known,
    w.flags_triggered
FROM v_early_warning AS w
LEFT JOIN (
    SELECT *
    FROM early_warning_history
    WHERE snapshot_date < $day
    QUALIFY ROW_NUMBER() OVER (PARTITION BY company_number ORDER BY snapshot_date DESC) = 1
) AS last
    ON last.company_number = w.company_number
WHERE last.company_number IS NULL
   OR last.risk_level      IS DISTINCT FROM w.risk_level
   OR last.red_flag_count  IS DISTINCT FROM w.red_flag_count
   OR last.risk_points     IS DISTINCT FROM w.risk_points
   OR last.flags_known     IS DISTINCT FROM w.flags_known
   OR last.flags_triggered IS DISTINCT FROM w.flags_triggered
"""

SUMMARY_SQL = """
SELECT event_type,
       count(*)                                        AS changes,
       count(*) FILTER (WHERE risk_level_before = 'high')   AS were_high,
       count(*) FILTER (WHERE risk_level_before = 'medium') AS were_medium,
       count(*) FILTER (WHERE risk_level_before IS NULL)    AS no_warning_saved
FROM v_status_changes
GROUP BY event_type
ORDER BY changes DESC
"""

LATEST_SQL = """
SELECT detected_on, company_number, left(coalesce(company_name, ''), 30) AS name,
       event_type, previous_status || ' -> ' || new_status AS status,
       risk_level_before
FROM v_status_changes
ORDER BY detected_on DESC, company_number
LIMIT ?
"""


def record_warning_levels(con: duckdb.DuckDBPyConnection, day: date | None = None) -> int:
    """Save the day's warning levels (changed companies only). Returns rows saved.

    Safe to re-run on the same day: that day's rows are replaced, not duplicated.
    """
    day = day or date.today()
    create_views(con)
    # Delete + insert as one unit: if anything fails, neither happens.
    con.begin()
    try:
        con.execute("DELETE FROM early_warning_history WHERE snapshot_date = ?", [day])
        con.execute(RECORD_SQL, {"day": day})
        con.commit()
    except Exception:
        con.rollback()
        raise
    # fetchall, not fetchone: DuckDB keeps a half-read result open, which
    # would block the caller's next con.sql(...) on this connection.
    [(saved,)] = con.execute(
        "SELECT count(*) FROM early_warning_history WHERE snapshot_date = ?", [day]
    ).fetchall()
    return saved


def main() -> None:
    parser = argparse.ArgumentParser(description="Company status changes.")
    parser.add_argument("--record", action="store_true",
                        help="save today's warning levels first (the daily run does this)")
    parser.add_argument("--top", type=int, default=20, help="how many recent changes to list")
    args = parser.parse_args()

    con = get_connection()
    create_views(con)
    if args.record:
        saved = record_warning_levels(con)
        print(f"Saved warning levels for {saved:,} companies whose score changed.\n")

    print("Status changes by type (risk level = the warning we had BEFORE the change):\n")
    print_query(con, SUMMARY_SQL)
    print(f"\nLatest {args.top} changes:\n")
    print_query(con, LATEST_SQL, [args.top])
    con.close()


if __name__ == "__main__":
    main()
