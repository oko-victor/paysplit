from decimal import Decimal

import pytest

from app.core.money import naira_to_kobo, percentage_of


def test_naira_to_kobo_uses_integer_minor_units():
    assert naira_to_kobo("123.45") == 12_345


def test_naira_to_kobo_rounds_half_up():
    assert naira_to_kobo("1.005") == 101


@pytest.mark.parametrize("value", ["-1", "NaN", "Infinity"])
def test_naira_to_kobo_rejects_invalid_values(value):
    with pytest.raises(ValueError):
        naira_to_kobo(value)


def test_percentage_of_uses_decimal_rounding():
    assert percentage_of(10_001, Decimal("10")) == 1_000
