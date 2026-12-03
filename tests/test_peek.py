"""Tests for the peek helper."""

from distress_radar.db import get_connection
from distress_radar.peek import list_objects
from distress_radar.ratios import create_views


def test_lists_tables_before_views():
    con = get_connection(":memory:")
    create_views(con)
    names = list_objects(con)
    assert names[:2] == ["accounts_balance_sheet", "company_profile"]  # tables first
    assert "v_early_warning" in names
