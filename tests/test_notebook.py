"""Week 3, step 4 tests: the analysis notebook and its read-only data loader."""

import json
from datetime import date
from pathlib import Path

import pytest

from distress_radar.db import get_connection, load_into_memory, save_accounts
from distress_radar.ratios import create_views

NOTEBOOK = Path(__file__).parents[1] / "notebooks" / "01_first_look.ipynb"


def make_db(path):
    con = get_connection(path)
    save_accounts(con, [{"source_file": "a.html", "company_number": "00000001",
                         "bulk_date": date(2026, 12, 1), "net_assets": -5}])
    create_views(con)
    con.close()


def test_copy_has_the_data_and_leaves_the_file_untouched(tmp_path):
    db = tmp_path / "distress.duckdb"
    make_db(db)
    before = db.read_bytes()

    con = load_into_memory(db)
    create_views(con)
    assert con.execute("SELECT count(*) FROM v_early_warning").fetchall() == [(1,)]
    con.execute("DELETE FROM accounts_balance_sheet")    # changes the copy only
    con.close()

    assert db.read_bytes() == before
    # The file is free again: the daily ingest could open it for writing.
    get_connection(db).close()


def test_missing_database_gives_a_clear_message(tmp_path):
    with pytest.raises(FileNotFoundError, match="backup restore"):
        load_into_memory(tmp_path / "nothing.duckdb")


def test_notebook_ran_cleanly_and_shows_its_charts():
    nb = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
    outputs = [o for cell in nb["cells"] for o in cell.get("outputs", [])]
    assert not [o for o in outputs if o["output_type"] == "error"]
    charts = [o for o in outputs if "image/png" in o.get("data", {})]
    assert len(charts) == 4


def test_notebook_contains_no_local_paths_or_secrets():
    text = NOTEBOOK.read_text(encoding="utf-8")
    assert "C:\\\\Users" not in text and "/home/" not in text
    assert "COMPANIES_HOUSE_API_KEY" not in text
