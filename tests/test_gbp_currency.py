from decimal import Decimal

import pytest

from bot.utils.helpers import format_gbp, parse_gbp_amount


@pytest.mark.parametrize(
    ("minor_units", "expected"),
    [
        (0, "£0.00"),
        (1, "£0.01"),
        (99, "£0.99"),
        (100, "£1.00"),
        (125, "£1.25"),
        (1000, "£10.00"),
        (10000, "£100.00"),
        (-125, "-£1.25"),
    ],
)
def test_format_gbp_uses_pence(minor_units, expected):
    assert format_gbp(minor_units) == expected


@pytest.mark.parametrize(
    ("entered", "expected_pence"),
    [
        ("1", 100),
        ("1.25", 125),
        ("0.01", 1),
        ("100.00", 10000),
        ("1,000.50", 100050),
    ],
)
def test_parse_gbp_amount_to_pence(entered, expected_pence):
    assert parse_gbp_amount(entered) == expected_pence


@pytest.mark.parametrize("entered", ["0", "-1", "1.001", "abc", "NaN", "Infinity"])
def test_parse_gbp_amount_rejects_invalid_values(entered):
    with pytest.raises(ValueError):
        parse_gbp_amount(entered)
