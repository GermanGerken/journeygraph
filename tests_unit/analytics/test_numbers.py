"""How diff statements and reports write numbers."""

from __future__ import annotations

import pytest

from journeygraph.analytics._numbers import format_decimal


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1.27535, "1.275"),
        (0.802884, "0.8029"),
        (0.1, "0.1"),
        (20, "20"),
        (0.0, "0"),
        (999.96, "1,000"),
        (464897.0, "464,897"),
        (1020890.7, "1,020,891"),
        (-61269.4, "-61,269"),
        (0.00002, "0.00002"),
        (-0.000123456, "-0.0001235"),
    ],
)
def test_four_significant_digits_without_exponents(value: float, expected: str) -> None:
    assert format_decimal(value) == expected


def test_sign_is_shown_on_request() -> None:
    assert format_decimal(-0.47247, sign=True) == "-0.4725"
    assert format_decimal(999.96, sign=True) == "+1,000"
    assert format_decimal(0.05, sign=True) == "+0.05"


def test_non_finite_values_are_written_as_python_does() -> None:
    assert format_decimal(float("inf")) == "inf"
    assert format_decimal(float("nan")) == "nan"
