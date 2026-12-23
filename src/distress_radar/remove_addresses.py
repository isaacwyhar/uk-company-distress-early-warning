"""Remove company addresses saved by older versions (data minimisation).

Until 23 Dec 2026 the profile lookup kept the API's full answer, which includes
the registered office address. The score never uses it, and a small company's
registered office can be the owner's home. New lookups no longer save it; this
job cleans the rows saved before that.

Two steps, because deleting is not the same as erasing:
  1. take the address out of every saved profile
  2. rewrite the database into a fresh file. DuckDB, like a hard disk, only
     marks old data as free space, so the text could still sit in the file
     (and in its public backups) after step 1.

Run it with:
    python -m distress_radar.remove_addresses

Safe to run every day: once the database is clean it finds nothing to do. It
also cleans a database restored from an old backup.
"""

import json
import os
from pathlib import Path

import duckdb

from distress_radar.company_profile import without_addresses
from distress_radar.config import DB_PATH


def remove_addresses(con: duckdb.DuckDBPyConnection) -> int:
    """Step 1: take addresses out of the saved profiles. Returns rows changed."""
    if not con.execute("SELECT count(*) FROM information_schema.tables "
                       "WHERE table_name = 'company_profile'").fetchone()[0]:
        return 0
    changed = []
    for number, day, raw in con.execute(
        "SELECT company_number, snapshot_date, raw_json::VARCHAR FROM company_profile "
        "WHERE raw_json::VARCHAR ILIKE '%address%'"
    ).fetchall():
        profile = json.loads(raw)
        clean = without_addresses(profile)
        if clean != profile:  # e.g. a company NAME containing "address" is left alone
            changed.append((json.dumps(clean), number, day))
    if changed:
        con.execute("BEGIN")
        con.executemany("UPDATE company_profile SET raw_json = ? "
                        "WHERE company_number = ? AND snapshot_date = ?", changed)
        con.execute("COMMIT")
    return len(changed)


def rewrite_database(db_path: Path) -> None:
    """Step 2: copy everything into a new file, then put it in the old one's place.

    The old file is replaced only after the copy is complete and has the same
    number of rows in every table, so a failure leaves the original untouched.
    """
    db_path = Path(db_path)
    new_path = db_path.with_name(db_path.name + ".new")
    new_path.unlink(missing_ok=True)
    con = duckdb.connect()  # in memory; both files are attached to it
    try:
        con.execute(f"ATTACH '{_quoted(db_path)}' AS old (READ_ONLY)")
        con.execute(f"ATTACH '{_quoted(new_path)}' AS new")
        con.execute("COPY FROM DATABASE old TO new")
        tables = [name for (name,) in con.execute(
            "SELECT table_name FROM duckdb_tables() WHERE database_name = 'old'").fetchall()]
        for table in tables:
            before, after = con.execute(
                f'SELECT (SELECT count(*) FROM old."{table}"), (SELECT count(*) FROM new."{table}")'
            ).fetchone()
            if before != after:
                raise RuntimeError(f"{table}: {before:,} rows became {after:,}; keeping the old file.")
    except Exception:
        con.close()
        new_path.unlink(missing_ok=True)
        raise
    con.close()
    os.replace(new_path, db_path)


def _quoted(path: Path) -> str:
    return str(path).replace("'", "''")


def main(db_path: Path = DB_PATH) -> None:
    if not Path(db_path).exists():
        print("No database yet: nothing to clean.")
        return
    con = duckdb.connect(str(db_path))
    changed = remove_addresses(con)
    con.close()
    if not changed:
        print("No addresses saved: nothing to clean.")
        return
    rewrite_database(db_path)
    print(f"Removed the address from {changed:,} saved profiles and rewrote the database file.")


if __name__ == "__main__":
    main()
