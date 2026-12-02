"""Step 1 tests: the project skeleton and database connection work."""

import pytest

from distress_radar import config
from distress_radar.db import get_connection


def test_data_folders_exist():
    # The folders we rely on later must be present in the repo.
    assert config.RAW_DIR.is_dir()
    assert config.PROCESSED_DIR.is_dir()


def test_duckdb_can_run_sql():
    # ":memory:" = a throwaway database that lives only during this test.
    con = get_connection(":memory:")
    result = con.execute("SELECT 1 + 1").fetchone()[0]
    assert result == 2


def test_missing_api_key_gives_clear_error(monkeypatch):
    # monkeypatch temporarily removes the variable, just for this test.
    monkeypatch.delenv("COMPANIES_HOUSE_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="COMPANIES_HOUSE_API_KEY"):
        config.get_api_key()


def test_api_key_is_read_from_environment(monkeypatch):
    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "fake-key-for-test")
    assert config.get_api_key() == "fake-key-for-test"
