"""Step 2 tests: turning iXBRL tags into correct numbers."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from distress_radar.ixbrl_parser import parse_ixbrl, parse_number

FIXTURE = Path(__file__).parent / "fixtures" / "sample_accounts.html"


# parametrize = run the same test once per line of inputs/expected output.
@pytest.mark.parametrize(
    "text, fmt, scale, sign, expected",
    [
        ("234,812", "ixt:numcommadot", "0", "", Decimal("234812")),
        ("1,234", "ixt2:numdotdecimal", "3", "", Decimal("1234000")),     # thousands
        ("250", "ixt2:numdotdecimal", "3", "-", Decimal("-250000")),      # negative
        ("12.50", "ixt2:numdotdecimal", "0", "", Decimal("12.50")),
        ("1.234,56", "ixt:numcommadecimal", "0", "", Decimal("1234.56")),  # European style
        ("1250", "ixt2:numdotdecimal", "-2", "", Decimal("12.50")),       # pence -> pounds
        ("-", "ixt2:zerodash", "0", "", Decimal("0")),                     # dash = zero
        ("", "ixt2:nocontent", "0", "", None),                             # no value
    ],
)
def test_parse_number(text, fmt, scale, sign, expected):
    assert parse_number(text, fmt, scale, sign) == expected


@pytest.fixture
def row():
    return parse_ixbrl(FIXTURE.read_bytes(), source_name=FIXTURE.name)


def test_identity_and_periods(row):
    assert row["company_number"] == "01234567"
    assert row["period_start"] == date(2025, 4, 1)
    assert row["period_end"] == date(2026, 3, 31)
    assert row["prior_period_end"] == date(2025, 3, 31)


def test_company_name_from_the_cover_page(row):
    # The director's copy has a dimension, so the plain cover-page copy wins;
    # the line break, the <span> and the double space become single spaces.
    assert row["company_name"] == "TEST TRADING LIMITED"


def test_company_name_missing_is_none():
    html = FIXTURE.read_bytes().replace(b"EntityCurrentLegalOrRegisteredName", b"SomethingElse")
    assert parse_ixbrl(html, source_name=FIXTURE.name)["company_name"] is None


def test_current_year_figures(row):
    assert row["current_assets"] == Decimal("1200000")
    assert row["total_assets"] == Decimal("1250000")          # 50k fixed + 1,200k current
    assert row["creditors_within_one_year"] == Decimal("1500000")  # not the 999k after-one-year
    assert row["net_assets"] == Decimal("-250000")            # sign="-" applied
    assert row["cash"] == Decimal("15000")


def test_prior_year_figures(row):
    assert row["current_assets_prior"] == Decimal("900000")
    assert row["total_assets_prior"] == Decimal("960000")
    assert row["creditors_within_one_year_prior"] == Decimal("700000")
    assert row["net_assets_prior"] == Decimal("260000")
    assert row["cash_prior"] == Decimal("0")                  # dash = zero


@pytest.mark.parametrize(
    "dims, accepted",
    [
        ({"MaturitiesOrExpirationPeriodsDimension": "WithinOneYear"}, True),
        ({"FinancialInstrumentCurrentNon-currentDimension": "CurrentFinancialInstruments"}, True),
        ({"MaturitiesOrExpirationPeriodsDimension": "WithinOneYear",
          "FinancialInstrumentCurrentNon-currentDimension": "CurrentFinancialInstruments"}, True),
        ({"MaturitiesOrExpirationPeriodsDimension": "AfterOneYear"}, False),
        ({"FinancialInstrumentCurrentNon-currentDimension": "Non-currentFinancialInstruments"}, False),
        ({}, False),  # "Creditors" with no dimension = total creditors, ambiguous
        ({"MaturitiesOrExpirationPeriodsDimension": "WithinOneYear",
          "CharityFundsDimension": "TotalUnrestrictedFunds"}, False),
    ],
)
def test_which_creditors_count_as_within_one_year(dims, accepted):
    from distress_radar.ixbrl_parser import _dims_ok
    assert _dims_ok("creditors_within_one_year", dims) is accepted


def test_file_without_figures_returns_none():
    html = b'<html xmlns="http://www.w3.org/1999/xhtml"><body>No tags here</body></html>'
    assert parse_ixbrl(html) is None
