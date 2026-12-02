"""One shared rule for cleaning Companies House company numbers.

A company number is always 8 characters: either 8 digits ("00021205") or a
2-letter prefix plus 6 digits ("SC702592" = Scotland, "NI..." = Northern
Ireland, "OC..." = LLP...). Leading zeros get lost all the time (Excel,
some filing software), so we put them back.
"""

import re

# Optional 1-2 letters, then 1-8 digits, nothing else.
_PATTERN = re.compile(r"^([A-Z]{0,2})(\d{1,8})$")


def clean_company_number(raw: str | None) -> str | None:
    """Return the 8-character company number, or None if `raw` is not one.

    "21205"     -> "00021205"
    " sc702592" -> "SC702592"
    "http://www.companieshouse.gov.uk/" -> None
    """
    if raw is None:
        return None
    text = raw.strip().upper()
    match = _PATTERN.match(text)
    if not match:
        return None
    prefix, digits = match.groups()
    if len(prefix) + len(digits) > 8:
        return None
    return prefix + digits.zfill(8 - len(prefix))
