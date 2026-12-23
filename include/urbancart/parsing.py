"""T3: parse the POS values. Every function raises ValueError for a value it can't accept."""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Tashkent")

# The three timestamp layouts the POS systems use. Each regex is paired with its strptime format.
SOLD_AT_FORMATS = [
    (r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", "%Y-%m-%d %H:%M:%S"),
    (r"\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}:\d{2}", "%d.%m.%Y %H:%M:%S"),
    (r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:\d{2})", "%Y-%m-%dT%H:%M:%S%z"),
]

# optional minus, digits, and at most one decimal separator followed by digits
NUMBER = re.compile(r"-?\d+([.,]\d+)?", re.ASCII)


def parse_sold_at(text: str) -> dt.datetime:
    """'2026-12-05 14:40:47', '05.12.2026 14:40:47' (Tashkent), '2026-12-05T09:40:47Z',
    '2026-12-05T14:40:47+05:00'  ->  timezone-aware datetime in Asia/Tashkent."""
    for pattern, fmt in SOLD_AT_FORMATS:
        # strptime alone is too forgiving (it accepts "2026-12-5"), so check the shape first
        if re.fullmatch(pattern, text, re.ASCII):
            ts = dt.datetime.strptime(text, fmt)  # ValueError for dates like 31.02
            if ts.tzinfo is None:
                return ts.replace(tzinfo=TZ)
            return ts.astimezone(TZ)
    raise ValueError(f"unknown timestamp: {text!r}")


def business_date_of(ts: dt.datetime) -> dt.date:
    """The business day of a timestamp: it runs from 04:00 to 03:59:59 next day, Tashkent time."""
    return (ts.astimezone(TZ) - dt.timedelta(hours=4)).date()


def parse_decimal(text: str) -> Decimal:
    """'12500' -> 12500, '0,848' -> 0.848, '-2' -> -2. Anything else -> ValueError."""
    if not NUMBER.fullmatch(text):
        raise ValueError(f"not a number: {text!r}")
    return Decimal(text.replace(",", "."))


def parse_qty(text: str, unit: str) -> Decimal:
    """Not 0; a whole number when unit == 'pcs'. Negative = refund."""
    qty = parse_decimal(text)
    if qty == 0:
        raise ValueError("qty is 0")
    if unit == "pcs" and qty != qty.to_integral_value():
        raise ValueError(f"pieces must be a whole number: {text!r}")
    return qty


def parse_price(text: str) -> Decimal:
    """Greater than 0."""
    price = parse_decimal(text)
    if price <= 0:
        raise ValueError(f"price must be positive: {text!r}")
    return price


def parse_discount(text: str) -> Decimal:
    """'' -> 0, '0.15' / '0,15' / '15%' -> 0.15. Must be >= 0 and < 1."""
    if text == "":
        return Decimal("0")
    if text.endswith("%"):
        discount = parse_decimal(text[:-1]) / 100
    else:
        discount = parse_decimal(text)
    if not 0 <= discount < 1:
        raise ValueError(f"discount out of range: {text!r}")
    return discount
