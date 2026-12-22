"""Readable number text shared by diff statements and the HTML reports."""

from __future__ import annotations

from math import floor, isfinite, log10


def format_decimal(value: float, sign: bool = False) -> str:
    """Format a number for reading: four significant digits, never exponent notation.

    Whole numbers and values of 1,000 or more are shown to the unit with thousands separators
    (1,020,891 rather than 1.02089e+06); smaller values keep four significant digits (1.275).
    """

    plus = "+" if sign else ""
    if not isfinite(value):
        return str(value)
    if isinstance(value, int) or abs(value) >= 1000:
        return f"{value:{plus},.0f}"
    if value == 0 or abs(value) >= 1e-4:
        return f"{value:{plus},.4g}"
    places = 3 - floor(log10(abs(value)))
    return f"{value:{plus}.{places}f}".rstrip("0")
