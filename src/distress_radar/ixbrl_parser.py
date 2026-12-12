"""Read balance-sheet figures out of one iXBRL accounts file.

Background (what an iXBRL file looks like)
------------------------------------------
An iXBRL file is a normal web page (the accounts as you would read them)
with hidden "tags" wrapped around each number, for example:

    <ix:nonFraction name="core:CurrentAssets" contextRef="B"
                    scale="0" sign="-" format="ixt:numcommadot">234,812</ix:nonFraction>

- name        which line item this is (taxonomy "concept"). The prefix before
              the colon ("core", "uk-core", "ns5"...) differs between filing
              software, so we only look at the part after the colon.
- contextRef  points to a <xbrli:context> that says WHICH DATE the number is
              for (current year vs prior year) and any "dimensions", e.g.
              "creditors falling due WITHIN ONE YEAR".
- scale       the displayed number is in units of 10**scale
              (scale="3" means the page shows thousands: 1,234 -> 1,234,000).
- sign="-"    the true value is negative. Brackets on the page are NOT part of
              the tag text; the sign attribute is the only reliable signal.
- format      how the text is written: "1,234.56", "1.234,56", "-" for zero...
"""

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from lxml import etree

from distress_radar.company_numbers import clean_company_number

# Which concept names we accept for each output field, in order of preference.
# (Names differ slightly between the FRS 102 taxonomy and the old UK GAAP one.)
CONCEPTS = {
    "total_assets": ["TotalAssets"],  # rarely tagged; usually derived (see below)
    "fixed_assets": ["FixedAssets"],
    "current_assets": ["CurrentAssets"],
    "creditors_within_one_year": ["Creditors", "CreditorsDueWithinOneYear"],
    "net_assets": ["NetAssetsLiabilities", "Equity"],  # equal on a balance sheet
    "cash": ["CashBankOnHand", "CashCashEquivalents"],
}

# The fields we finally store (fixed_assets is only a helper for total assets).
OUTPUT_FIELDS = ["total_assets", "current_assets", "creditors_within_one_year", "net_assets", "cash"]

# Text facts use <ix:nonNumeric> instead of <ix:nonFraction>. The company's
# registered name is tagged on the cover page of almost every filing
# (7,891 of 7,935 files on 7 Nov 2026), e.g.
#     <ix:nonNumeric name="bus:EntityCurrentLegalOrRegisteredName"
#                    contextRef="dur">THE HARRINGTON FACTORY COMPANY LIMITED</ix:nonNumeric>
NAME_CONCEPT = "EntityCurrentLegalOrRegisteredName"

# Formats meaning "this cell shows a dash, i.e. zero".
ZERO_FORMATS = {"zerodash", "numdash", "fixedzero", "fixed-zero"}
# Formats where the comma is the decimal point (European style "1.234,56").
COMMA_DECIMAL_FORMATS = {"numcommadecimal", "numdotcomma", "numspacecomma"}


def _local(name: str) -> str:
    """'uk-core:CurrentAssets' -> 'CurrentAssets' (drop the prefix)."""
    return name.split(":")[-1]


def parse_number(text: str, fmt: str = "", scale: str | int = 0, sign: str = "") -> Decimal | None:
    """Turn the visible text of a tagged number into its true value.

    >>> parse_number("1,234", scale="3", sign="-")
    Decimal('-1234000')
    """
    fmt = _local(fmt or "").lower()
    if fmt == "nocontent":
        return None
    if fmt in ZERO_FORMATS:
        return Decimal(0)

    text = (text or "").strip()
    if text in {"", "-", "–", "—"}:  # plain dash / en dash / em dash
        return Decimal(0)

    if fmt in COMMA_DECIMAL_FORMATS:
        # "1.234,56" -> "1234.56"
        text = text.replace(".", "").replace(" ", "").replace(",", ".")
    # Keep only digits and the decimal point (drops commas, spaces, £ signs...).
    cleaned = re.sub(r"[^0-9.]", "", text)
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None

    value = value.scaleb(int(scale or 0))  # value * 10**scale, without float rounding
    if sign == "-":
        value = -value
    return value


def _read_contexts(root) -> dict[str, dict]:
    """Map each context id to its date(s) and dimensions.

    Returns e.g. {"B": {"instant": date(2026,6,30), "start": None, "end": None,
                        "dims": {}}, ...}
    """
    contexts = {}
    # "{*}context" = an element called "context" in any XML namespace.
    for ctx in root.iter("{*}context"):
        def find_date(tag):
            el = ctx.find(f".//{{*}}{tag}")
            return date.fromisoformat(el.text.strip()[:10]) if el is not None and el.text else None

        dims = {}
        for member in ctx.iter("{*}explicitMember"):
            dims[_local(member.get("dimension", ""))] = _local((member.text or "").strip())
        for member in ctx.iter("{*}typedMember"):
            dims[_local(member.get("dimension", ""))] = "typed"

        identifier = ctx.find(".//{*}identifier")  # the company the facts belong to

        contexts[ctx.get("id")] = {
            "instant": find_date("instant"),
            "start": find_date("startDate"),
            "end": find_date("endDate"),
            "dims": dims,
            "entity": (identifier.text or "").strip() if identifier is not None else "",
            # Some filing software swaps the two, putting the number in
            # scheme="..." and the website address as the text.
            "entity_scheme": identifier.get("scheme", "") if identifier is not None else "",
        }
    return contexts


def _dims_ok(field: str, dims: dict) -> bool:
    """Is this context the plain balance-sheet figure we want?

    Most fields must have NO dimensions (a dimension means it is a breakdown,
    e.g. "share class 1" or "director 2"). Creditors are the exception: the
    balance-sheet line is "Creditors" plus a dimension saying "within one year".
    Filing software says this in one of two ways (measured on a real day:
    ~3,900 files use the first, ~2,000 only the second), sometimes both:
        MaturitiesOrExpirationPeriodsDimension = WithinOneYear
        FinancialInstrumentCurrentNon-currentDimension = CurrentFinancialInstruments
    """
    if field != "creditors_within_one_year":
        return not dims

    maturity = dims.get("MaturitiesOrExpirationPeriodsDimension")
    current = dims.get("FinancialInstrumentCurrentNon-currentDimension")
    other_dims = set(dims) - {"MaturitiesOrExpirationPeriodsDimension",
                              "FinancialInstrumentCurrentNon-currentDimension"}
    if other_dims:  # e.g. a charity fund or group/company split: not the main line
        return False
    says_within_one_year = maturity == "WithinOneYear" or current == "CurrentFinancialInstruments"
    contradicts = maturity == "AfterOneYear" or current == "Non-currentFinancialInstruments"
    return says_within_one_year and not contradicts


def _company_name(root, contexts: dict) -> str | None:
    """The registered company name from the cover page, or None if not tagged.

    The name can be tagged more than once (cover page, directors' report...).
    A copy with dimensions could be about someone else (e.g. the parent
    company), so a plain, dimension-free copy is preferred. Line breaks and
    double spaces inside the tag are tidied into single spaces.
    """
    found = []
    for el in root.iter("{*}nonNumeric"):
        if _local(el.get("name", "")) != NAME_CONCEPT:
            continue
        text = " ".join("".join(el.itertext()).split())  # collapse all whitespace
        if not text:
            continue
        ctx = contexts.get(el.get("contextRef")) or {}
        found.append((text, bool(ctx.get("dims"))))
    if not found:
        return None
    plain = [text for text, has_dims in found if not has_dims]
    return plain[0] if plain else found[0][0]


def _read_xml(content: bytes):
    """Turn the file's bytes into an XML tree (None if it cannot be read)."""
    # Downloaded files are untrusted: never fetch anything from the network or
    # expand XML entities. recover=True tolerates slightly malformed files.
    parser = etree.XMLParser(recover=True, huge_tree=True,
                             resolve_entities=False, no_network=True)
    return etree.fromstring(content, parser=parser)


def read_company_name(content: bytes) -> str | None:
    """Only the company name from one iXBRL file (used to fill in old rows)."""
    root = _read_xml(content)
    if root is None:
        return None
    return _company_name(root, _read_contexts(root))


def parse_ixbrl(content: bytes, source_name: str = "") -> dict | None:
    """Parse one iXBRL file and return one row of balance-sheet data.

    Returns None if the file has none of the figures we look for.
    """
    root = _read_xml(content)
    if root is None:
        return None

    contexts = _read_contexts(root)

    # Look up: concept name -> field name, e.g. "Equity" -> "net_assets".
    concept_to_field = {c: f for f, names in CONCEPTS.items() for c in names}

    # facts[(field, concept, date)] = value. First occurrence wins: the same
    # figure is often tagged twice (balance sheet + notes) with the same value.
    facts: dict[tuple, Decimal] = {}
    for el in root.iter("{*}nonFraction"):
        concept = _local(el.get("name", ""))
        field = concept_to_field.get(concept)
        ctx = contexts.get(el.get("contextRef"))
        if field is None or ctx is None or ctx["instant"] is None:
            continue
        if not _dims_ok(field, ctx["dims"]):
            continue
        value = parse_number("".join(el.itertext()), el.get("format"),
                             el.get("scale", 0), el.get("sign", ""))
        if value is not None:
            facts.setdefault((field, concept, ctx["instant"]), value)

    if not facts:
        return None

    # Current period end = latest balance-sheet date; prior = the one before it.
    dates = sorted({d for (_, _, d) in facts}, reverse=True)
    period_end = dates[0]
    prior_end = dates[1] if len(dates) > 1 else None

    def get(field, on_date):
        """Value of `field` on `on_date`, trying concept names in preference order."""
        for concept in CONCEPTS[field]:
            if (field, concept, on_date) in facts:
                return facts[(field, concept, on_date)]
        return None

    def total_assets(on_date):
        # UK small-company balance sheets rarely show "total assets", so derive it:
        # total assets = fixed assets + current assets (a missing line means none).
        tagged = get("total_assets", on_date)
        if tagged is not None:
            return tagged
        current = get("current_assets", on_date)
        if current is None:
            return None
        return (get("fixed_assets", on_date) or Decimal(0)) + current

    # Period start = start of the (dimension-free) reporting period that ends on period_end.
    starts = [c["start"] for c in contexts.values()
              if c["end"] == period_end and c["start"] and not c["dims"]]

    # Company number, most reliable source first:
    #   1. the file name, which Companies House itself writes
    #      (bulk files look like Prod223_4346_00021205_20260630.html);
    #   2. the XBRL entity identifier, written by the filing software;
    #   3. the identifier's scheme attribute (for software that swaps them).
    candidates = []
    if source_name.count("_") >= 3:
        candidates.append(source_name.split("_")[2])
    for c in contexts.values():
        candidates += [c["entity"], c["entity_scheme"]]
    company_number = next(
        (clean for raw in candidates if (clean := clean_company_number(raw))), None
    )

    row = {
        "company_number": company_number,
        "company_name": _company_name(root, contexts),
        "period_start": min(starts) if starts else None,
        "period_end": period_end,
        "prior_period_end": prior_end,
    }
    def value_for(field, on_date):
        if on_date is None:
            return None
        if field == "total_assets":
            return total_assets(on_date)
        return get(field, on_date)

    for field in OUTPUT_FIELDS:
        row[field] = value_for(field, period_end)               # e.g. "cash"
        row[f"{field}_prior"] = value_for(field, prior_end)     # e.g. "cash_prior"
    return row
