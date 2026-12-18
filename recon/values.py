"""Strict parsing of money, dates, identifiers and statuses.

Every parser raises ``ValueError`` with a message that tells the bookkeeper
how to fix the export. Messages never echo more than a short, truncated copy
of the offending cell.
"""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal, InvalidOperation

MAX_AMOUNT = Decimal("999999999999.99")
CENT = Decimal("0.01")

_AMOUNT_RE = re.compile(
    r"^(?P<neg>-)?\$?(?P<num>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<frac>\d+))?)$"
)
_PAREN_RE = re.compile(r"^\((?P<inner>[^()]+)\)$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FOREIGN_SYMBOLS = set("€£¥₹₩₽₺₪₫₱₦₴₡₲₵¢")
_NONFINITE = {"nan", "inf", "-inf", "+inf", "infinity", "-infinity", "+infinity", "snan"}


def short(value: str, limit: int = 24) -> str:
    value = value.replace("\n", " ").replace("\r", " ")
    return value if len(value) <= limit else value[: limit - 1] + "…"


def parse_amount(raw: str) -> Decimal:
    """Parse a USD amount with at most two fractional digits.

    Accepts ``1234.5``, ``1,234.50``, ``$1,234.50``, ``-200``, ``(200.00)``
    and an optional ``USD`` prefix or suffix. Rejects other currencies,
    scientific notation, NaN/Infinity and more than two decimals.
    """
    text = (raw or "").strip()
    if not text:
        raise ValueError("Amount is required.")
    lowered = text.lower()
    if lowered in _NONFINITE:
        raise ValueError(f"'{short(text)}' is not a finite amount. Enter a number such as 1250.00.")
    if any(ch in _FOREIGN_SYMBOLS for ch in text):
        raise ValueError("Only USD amounts are supported in the pilot. Convert the export to USD.")
    upper = text.upper()
    if upper.startswith("USD"):
        text = text[3:].strip()
    elif upper.endswith("USD"):
        text = text[:-3].strip()
    if re.search(r"[A-Za-z]", text):
        if re.search(r"\d[eE][-+]?\d", text):
            raise ValueError(f"'{short(raw)}' uses scientific notation. Format the column as a plain number with two decimals.")
        raise ValueError(f"'{short(raw)}' is not a USD amount. Only USD is supported; remove currency codes or text.")
    negative = False
    paren = _PAREN_RE.match(text)
    if paren:
        negative = True
        text = paren.group("inner").strip()
    text = text.replace(" ", "")
    if text.startswith("-$"):
        text = "-" + text[2:]
    match = _AMOUNT_RE.match(text)
    if not match:
        raise ValueError(f"'{short(raw)}' is not a valid amount. Use digits with an optional decimal point, e.g. 4500.00.")
    if match.group("neg"):
        if negative:
            raise ValueError(f"'{short(raw)}' has two negative signs.")
        negative = True
    frac = match.group("frac")
    if frac is not None and len(frac) > 2:
        raise ValueError(f"'{short(raw)}' has more than two decimal places. Round to cents in the export.")
    try:
        value = Decimal(match.group("num").replace(",", ""))
    except InvalidOperation:  # pragma: no cover - regex already guards this
        raise ValueError(f"'{short(raw)}' is not a valid amount.")
    if not value.is_finite():  # pragma: no cover
        raise ValueError("Amount must be finite.")
    if value > MAX_AMOUNT:
        raise ValueError("Amount is too large for this pilot (maximum 999,999,999,999.99).")
    value = value.quantize(CENT)
    return -value if negative else value


def parse_iso_date(raw: str) -> dt.date:
    text = (raw or "").strip()
    if not text:
        raise ValueError("Date is required.")
    if not _ISO_DATE_RE.match(text):
        raise ValueError(
            f"'{short(text)}' is not an ISO date. Use YYYY-MM-DD (for example 2026-10-31); "
            "formats like 10/11/2026 are ambiguous and are rejected."
        )
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"'{short(text)}' is not a real calendar date.")


def clean_identifier(raw: str | None) -> str:
    """Identifiers are text: trim surrounding whitespace only.

    Leading zeros, punctuation and case are preserved exactly.
    """
    return (raw or "").strip()


_PREFIX_RE = re.compile(r"^(?:pco|cor|ccd|co|cr|change|chg)(?=\d)")


def near_key(identifier: str) -> str:
    """A loose form used only to *flag* possible matches for human review.

    It is never used to merge records.
    """
    text = re.sub(r"[^0-9a-z]", "", identifier.casefold())
    text = _PREFIX_RE.sub("", text)
    text = re.sub(r"(?<![0-9])0+(?=[0-9])", "", text)
    return text


def money(value: Decimal | None, *, cents: bool = True) -> str:
    """Format USD for display: $4,500.00, -$200.00."""
    if value is None:
        return "—"
    sign = "-" if value < 0 else ""
    value = abs(value)
    if not cents and value == value.to_integral_value():
        return f"{sign}${value:,.0f}"
    return f"{sign}${value:,.2f}"


def money_plain(value: Decimal) -> str:
    """Question-style formatting: whole dollars drop the cents ($4,500)."""
    return money(value, cents=False)


def human_date(value: dt.date) -> str:
    return f"{value:%B} {value.day}, {value.year}"
