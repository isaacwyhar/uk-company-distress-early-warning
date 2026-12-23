"""Small helpers for the DuckDB database: open it, create tables, save rows."""

from datetime import datetime
from pathlib import Path

import duckdb

from distress_radar.company_numbers import clean_company_number
from distress_radar.config import DB_PATH


def get_connection(db_path: Path | str = DB_PATH) -> duckdb.DuckDBPyConnection:
    """Open (or create) the DuckDB database file and return a connection.

    `db_path` defaults to the project database, but tests pass ":memory:"
    so they never touch the real file.
    """
    if str(db_path) != ":memory:":
        # Make sure the folder exists before DuckDB tries to create the file.
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(str(db_path))


def load_into_memory(db_path: Path | str = DB_PATH) -> duckdb.DuckDBPyConnection:
    """Copy every table of the database file into a new in-memory database.

    For analysis (notebooks): the file is opened READ-ONLY and closed again,
    so nothing we do can change it, and the daily ingest is never blocked
    (DuckDB allows only one writer at a time). The copy takes about a second.
    """
    if not Path(db_path).exists():
        raise FileNotFoundError(
            f"No database at {db_path}. Get the latest copy first, e.g. "
            "python -m distress_radar.backup restore"
        )
    con = duckdb.connect(":memory:")
    quoted = str(db_path).replace("'", "''")  # SQL-escape any ' in the path
    con.execute(f"ATTACH '{quoted}' AS source (READ_ONLY)")
    tables = con.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_catalog = 'source' AND table_type = 'BASE TABLE'"
    ).fetchall()
    for (table,) in tables:
        con.execute(f'CREATE TABLE "{table}" AS SELECT * FROM source."{table}"')
    con.execute("DETACH source")
    return con


# Money columns use DECIMAL(20, 2): exact amounts with 2 decimal places,
# never the tiny rounding errors that floating-point numbers can have.
ACCOUNTS_COLUMNS = {
    "source_file": "VARCHAR PRIMARY KEY",  # one row per filed accounts document
    "bulk_date": "DATE",                   # which daily ZIP it came from
    "company_number": "VARCHAR",           # text, not a number: "SC702592", "00021205"
    "company_name": "VARCHAR",             # registered name on the cover page (week 6)
    "period_start": "DATE",
    "period_end": "DATE",
    "prior_period_end": "DATE",
    "total_assets": "DECIMAL(20, 2)",
    "total_assets_prior": "DECIMAL(20, 2)",
    "current_assets": "DECIMAL(20, 2)",
    "current_assets_prior": "DECIMAL(20, 2)",
    "creditors_within_one_year": "DECIMAL(20, 2)",
    "creditors_within_one_year_prior": "DECIMAL(20, 2)",
    "net_assets": "DECIMAL(20, 2)",
    "net_assets_prior": "DECIMAL(20, 2)",
    "cash": "DECIMAL(20, 2)",
    "cash_prior": "DECIMAL(20, 2)",
    "loaded_at": "TIMESTAMP",
}


# One row per company PER DAY: re-running on the same day overwrites that
# day's row, while different days build up a history. That history is what
# lets us spot a change later, e.g. "active" -> "liquidation".
COMPANY_PROFILE_COLUMNS = {
    "company_number": "VARCHAR",
    "snapshot_date": "DATE",
    "company_name": "VARCHAR",
    "company_status": "VARCHAR",
    "company_status_detail": "VARCHAR",
    "accounts_overdue": "BOOLEAN",
    "accounts_next_due": "DATE",
    "last_accounts_made_up_to": "DATE",
    "confirmation_statement_overdue": "BOOLEAN",
    "confirmation_statement_next_due": "DATE",
    "has_insolvency_history": "BOOLEAN",
    "date_of_cessation": "DATE",
    "raw_json": "JSON",                    # API answer without addresses, for later use
    "fetched_at": "TIMESTAMP",
}


# The early-warning view only shows TODAY's score. To test the warnings
# later ("was this company flagged BEFORE it went into liquidation?") we
# must remember past scores. To keep the table small, a company gets a new
# row only on days its score changes; its level on any date is its latest
# row on or before that date.
WARNING_HISTORY_COLUMNS = {
    "company_number": "VARCHAR",
    "snapshot_date": "DATE",
    "risk_level": "VARCHAR",
    "red_flag_count": "INTEGER",
    # Added in stage D (weighted signs); NULL in rows saved before that.
    "risk_points": "INTEGER",
    "flags_known": "INTEGER",
    "flags_triggered": "VARCHAR",
}


# Facts for every company on the register, from Companies House's free
# monthly snapshot (week 7, company_snapshot.py). About 5.7 million rows, so
# only the LATEST snapshot is kept (each load replaces the last one) and only
# the few columns the warning signs and later analysis need; names come from
# the accounts and the API instead. No primary key: an index on 5.7 million
# rows would make the database (and every backup) much bigger.
COMPANY_SNAPSHOT_COLUMNS = {
    "snapshot_date": "DATE",
    "company_number": "VARCHAR",
    "company_status": "VARCHAR",                   # API-style code: active, liquidation...
    "company_status_detail": "VARCHAR",            # e.g. active-proposal-to-strike-off
    "accounts_next_due": "DATE",
    "last_accounts_made_up_to": "DATE",
    "accounts_category": "VARCHAR",                # MICRO ENTITY, DORMANT, FULL...
    "confirmation_statement_next_due": "DATE",
    "charges_outstanding": "INTEGER",              # mortgages/charges not yet repaid
    "incorporation_date": "DATE",
    "sic_code": "VARCHAR",                         # first industry code, e.g. 62020
}


# Filing-history events of the riskier companies (stage D, step 3), from the
# API's filing history: only the few form types the warning signs use, and
# only their type, code and date. The history also names directors and owners;
# those fields are never stored.
FILING_EVENT_COLUMNS = {
    "company_number": "VARCHAR",
    "transaction_id": "VARCHAR PRIMARY KEY",
    "filing_date": "DATE",                         # when it reached the register
    "type": "VARCHAR",                             # form code: TM01, MR01, GAZ1...
    "description": "VARCHAR",                      # fixed code, e.g. gazette-notice-compulsory
}

# When each company's filing history was last looked up (one row per company),
# so a company with no recent events is "checked, none" rather than "unknown".
FILING_CHECK_COLUMNS = {
    "company_number": "VARCHAR PRIMARY KEY",
    "checked_on": "DATE",
    "filings_seen": "INTEGER",                     # items read (newest first, up to 100)
}


def _create_table(con, table: str, columns: dict, primary_key: list[str]) -> None:
    """CREATE TABLE IF NOT EXISTS, built from a {column: type} dict."""
    column_sql = ",\n    ".join(f'"{name}" {sql_type}' for name, sql_type in columns.items())
    if primary_key:
        column_sql += f",\n    PRIMARY KEY ({', '.join(primary_key)})"
    con.execute(f"CREATE TABLE IF NOT EXISTS {table} (\n    {column_sql}\n)")


def _upsert(con, table: str, columns: dict, rows: list[dict]) -> int:
    """Insert rows; a row whose primary key already exists replaces the old one.

    "INSERT OR REPLACE" makes every job safe to re-run: you get updated
    rows, never duplicates.
    """
    if not rows:
        return 0
    names = list(columns)
    placeholders = ", ".join("?" for _ in names)  # one "?" per column
    values = [[row.get(name) for name in names] for row in rows]
    con.executemany(
        f"INSERT OR REPLACE INTO {table} ({', '.join(names)}) VALUES ({placeholders})",
        values,
    )
    return len(rows)


def create_accounts_table(con: duckdb.DuckDBPyConnection) -> None:
    # source_file already carries PRIMARY KEY in its column type.
    _create_table(con, "accounts_balance_sheet", ACCOUNTS_COLUMNS, primary_key=[])
    _add_missing_columns(con, "accounts_balance_sheet", ACCOUNTS_COLUMNS)


def _add_missing_columns(con, table: str, columns: dict) -> None:
    """Give a table created by an older version any column it lacks.

    CREATE TABLE IF NOT EXISTS leaves an existing table exactly as it is, so
    the database restored from the backup would never get a new column such
    as company_name. ALTER TABLE ... ADD COLUMN adds it, empty (NULL) for the
    rows already there, like inserting a new blank column in Excel.
    Safe to run every time: columns that already exist are skipped.
    """
    existing = {name for (name,) in con.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = ?", [table]
    ).fetchall()}
    for name, sql_type in columns.items():
        if name not in existing:
            plain_type = sql_type.replace("PRIMARY KEY", "").strip()
            con.execute(f'ALTER TABLE {table} ADD COLUMN "{name}" {plain_type}')


def save_accounts(con: duckdb.DuckDBPyConnection, rows: list[dict]) -> int:
    """Save parsed accounts; one row per source file."""
    create_accounts_table(con)
    now = datetime.now()
    return _upsert(con, "accounts_balance_sheet", ACCOUNTS_COLUMNS,
                   [{**row, "loaded_at": now} for row in rows])


def repair_company_numbers(con: duckdb.DuckDBPyConnection) -> int:
    """Re-apply today's company-number rule to rows saved by older versions.

    The week 1 parser stored numbers such as "912163" (leading zeros lost) or
    even a website address. The parser was fixed in week 2, but rows already
    in the database kept the old value, so they never matched their company
    profile. Same rule as the parser: the number in the file name
    (Prod223_4363_00912163_20260331.html) first, else the stored value.
    Safe to run every time: rows that are already right are left alone.
    """
    create_accounts_table(con)
    fixes = []
    for source_file, stored in con.execute(
        "SELECT source_file, company_number FROM accounts_balance_sheet"
    ).fetchall():
        candidates = [source_file.split("_")[2]] if source_file.count("_") >= 3 else []
        candidates.append(stored)
        correct = next((c for raw in candidates if (c := clean_company_number(raw))), None)
        if correct and correct != stored:
            fixes.append((correct, source_file))
    if fixes:
        con.executemany(
            "UPDATE accounts_balance_sheet SET company_number = ? WHERE source_file = ?", fixes
        )
    return len(fixes)


def create_company_profile_table(con: duckdb.DuckDBPyConnection) -> None:
    _create_table(con, "company_profile", COMPANY_PROFILE_COLUMNS,
                  primary_key=["company_number", "snapshot_date"])


def create_snapshot_table(con: duckdb.DuckDBPyConnection) -> None:
    _create_table(con, "company_snapshot", COMPANY_SNAPSHOT_COLUMNS, primary_key=[])


def create_warning_history_table(con: duckdb.DuckDBPyConnection) -> None:
    _create_table(con, "early_warning_history", WARNING_HISTORY_COLUMNS,
                  primary_key=["company_number", "snapshot_date"])
    _add_missing_columns(con, "early_warning_history", WARNING_HISTORY_COLUMNS)


def create_filing_history_tables(con: duckdb.DuckDBPyConnection) -> None:
    # The primary keys are part of the column types above.
    _create_table(con, "filing_event", FILING_EVENT_COLUMNS, primary_key=[])
    _create_table(con, "filing_history_checked", FILING_CHECK_COLUMNS, primary_key=[])


def save_filing_history(con: duckdb.DuckDBPyConnection, company_number: str,
                        events: list[dict], filings_seen: int, checked_on) -> None:
    """Save one company's lookup: its events (new ones added) and the check date."""
    create_filing_history_tables(con)
    _upsert(con, "filing_event", FILING_EVENT_COLUMNS, events)
    _upsert(con, "filing_history_checked", FILING_CHECK_COLUMNS,
            [{"company_number": company_number, "checked_on": checked_on,
              "filings_seen": filings_seen}])


def save_company_profiles(con: duckdb.DuckDBPyConnection, rows: list[dict]) -> int:
    """Save company profiles; one row per company per day."""
    create_company_profile_table(con)
    now = datetime.now()
    return _upsert(con, "company_profile", COMPANY_PROFILE_COLUMNS,
                   [{**row, "snapshot_date": now.date(), "fetched_at": now} for row in rows])
