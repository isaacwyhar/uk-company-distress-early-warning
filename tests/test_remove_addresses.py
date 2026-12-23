"""Tests: company addresses are never saved, and old ones are erased."""

import json

import duckdb
import pytest

from distress_radar import remove_addresses as job
from distress_radar.company_profile import extract_profile_fields, without_addresses
from distress_radar.db import get_connection, save_company_profiles

STREET = "77 Zebra Crossing Lane"
PROFILE = {
    "company_number": "00021205",
    "company_name": "ADDRESS LABELS LIMITED",  # the word in a VALUE must survive
    "company_status": "active",
    "registered_office_address": {"address_line_1": STREET, "care_of": "A PERSON",
                                  "postal_code": "ZZ1 1ZZ"},
    "undeliverable_registered_office_address": False,
    "sic_codes": ["62020"],
    "branches": [{"name": "North", "service_address": {"address_line_1": STREET}}],
}


def old_style_rows(*numbers):
    """Rows as older versions saved them: the full answer, address included."""
    rows = []
    for number in numbers:
        row = extract_profile_fields({**PROFILE, "company_number": number})
        rows.append({**row, "raw_json": json.dumps({**PROFILE, "company_number": number})})
    return rows


def test_without_addresses_at_every_level():
    clean = without_addresses(PROFILE)
    assert clean == {"company_number": "00021205", "company_name": "ADDRESS LABELS LIMITED",
                     "company_status": "active", "sic_codes": ["62020"],
                     "branches": [{"name": "North"}]}
    assert "registered_office_address" in PROFILE  # the original is not changed


def test_new_lookups_do_not_save_the_address():
    saved = extract_profile_fields(PROFILE)["raw_json"]
    assert STREET not in saved and "A PERSON" not in saved
    assert json.loads(saved)["sic_codes"] == ["62020"]


def test_removes_old_addresses_and_keeps_everything_else():
    con = get_connection(":memory:")
    save_company_profiles(con, old_style_rows("00021205", "00021206"))
    before = con.execute("SELECT * EXCLUDE (raw_json) FROM company_profile ORDER BY 1").fetchall()
    assert job.remove_addresses(con) == 2
    assert con.execute("SELECT * EXCLUDE (raw_json) FROM company_profile ORDER BY 1").fetchall() == before
    raw = con.execute("SELECT raw_json::VARCHAR FROM company_profile").fetchall()
    assert all(STREET not in r and "62020" in r for (r,) in raw)
    assert job.remove_addresses(con) == 0  # clean: nothing to do the second time


def test_database_without_profiles_is_fine():
    assert job.remove_addresses(duckdb.connect()) == 0


def test_main_erases_the_text_from_the_file(tmp_path, capsys):
    path = tmp_path / "test.duckdb"
    con = get_connection(path)
    save_company_profiles(con, old_style_rows("00021205"))
    con.execute("CREATE VIEW v AS SELECT company_number FROM company_profile")
    con.close()
    assert STREET.encode() in path.read_bytes()  # it really is in the file at first

    job.main(path)
    assert "from 1 saved profiles" in capsys.readouterr().out
    assert STREET.encode() not in path.read_bytes()
    assert [p.name for p in tmp_path.iterdir()] == ["test.duckdb"]

    con = get_connection(path)
    assert con.execute("SELECT * FROM v").fetchall() == [("00021205",)]  # views copied too
    save_company_profiles(con, old_style_rows("00021205"))               # and the primary key
    assert con.execute("SELECT count(*) FROM company_profile").fetchone()[0] == 1
    con.close()


def test_failed_copy_keeps_the_original(tmp_path):
    path = tmp_path / "broken.duckdb"
    path.write_bytes(b"not a database" * 1000)
    with pytest.raises(duckdb.Error):
        job.rewrite_database(path)
    assert path.read_bytes().startswith(b"not a database")
    assert [p.name for p in tmp_path.iterdir()] == ["broken.duckdb"]


def test_no_database_yet(tmp_path, capsys):
    job.main(tmp_path / "missing.duckdb")
    assert "nothing to clean" in capsys.readouterr().out
