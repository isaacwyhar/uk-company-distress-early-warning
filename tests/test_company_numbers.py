"""Week 2, step 2 tests: one rule for cleaning company numbers."""

from pathlib import Path

import pytest

from distress_radar.company_numbers import clean_company_number
from distress_radar.ixbrl_parser import parse_ixbrl

FIXTURE = Path(__file__).parent / "fixtures" / "sample_accounts.html"


@pytest.mark.parametrize("raw, expected", [
    ("00021205", "00021205"),
    ("530625", "00530625"),          # leading zeros lost (seen in real filings)
    ("0506600", "00506600"),
    (" sc702592 ", "SC702592"),
    ("SC1234", "SC001234"),
    ("http://www.companieshouse.gov.uk/", None),  # not a number at all
    ("123456789", None),             # too long
    ("", None),
    (None, None),
])
def test_clean_company_number(raw, expected):
    assert clean_company_number(raw) == expected


def test_parser_handles_swapped_identifier_and_scheme():
    # Real filings exist where the software put the number in scheme="..."
    # and the website address as the identifier text.
    swapped = FIXTURE.read_bytes().replace(
        b'scheme="http://www.companieshouse.gov.uk/">01234567<',
        b'scheme="01234567">http://www.companieshouse.gov.uk/<',
    )
    assert parse_ixbrl(swapped)["company_number"] == "01234567"


def test_parser_prefers_number_in_bulk_file_name():
    row = parse_ixbrl(FIXTURE.read_bytes(), source_name="Prod223_4346_00530625_20260331.html")
    assert row["company_number"] == "00530625"
