from decimal import Decimal

import pytest

from app.services.split_engine import (
    AllocationStatus,
    SplitRule,
    SplitStatus,
    calculate_split,
)


def rule(rule_id, method, value, priority, created_order):
    return SplitRule(
        id=rule_id,
        name=rule_id,
        destination_type="wallet",
        destination_id=f"dest-{rule_id}",
        method=method,
        value=value,
        priority=priority,
        created_order=created_order,
    )


def test_fixed_and_percentage_use_original_salary_and_priority():
    result = calculate_split(
        60_000_000,
        [
            rule("tithe", "percentage", Decimal("10"), 1, 1),
            rule("mother", "fixed", 10_000_000, 2, 2),
            rule("savings", "fixed", 20_000_000, 3, 3),
        ],
    )
    assert [a.requested_kobo for a in result.allocations] == [6_000_000, 10_000_000, 20_000_000]
    assert result.allocated_kobo == 36_000_000
    assert result.remaining_kobo == 24_000_000
    assert result.status == SplitStatus.SUCCESSFUL


def test_insufficient_rule_is_skipped_and_next_rule_is_evaluated():
    result = calculate_split(
        1_000,
        [
            rule("first", "fixed", 800, 1, 1),
            rule("second", "fixed", 300, 2, 2),
            rule("third", "fixed", 100, 3, 3),
        ],
    )
    assert result.allocations[1].status == AllocationStatus.SKIPPED_INSUFFICIENT_FUNDS
    assert result.allocations[2].status == AllocationStatus.READY
    assert result.allocated_kobo == 900
    assert result.remaining_kobo == 100
    assert result.status == SplitStatus.PARTIALLY_COMPLETED


def test_equal_priority_uses_creation_order():
    result = calculate_split(
        1_000,
        [rule("later", "fixed", 700, 1, 2), rule("earlier", "fixed", 200, 1, 1)],
    )
    assert [a.rule_id for a in result.allocations] == ["earlier", "later"]


def test_percentage_is_based_on_original_salary_not_remaining():
    result = calculate_split(
        10_000,
        [rule("fixed", "fixed", 8_000, 1, 1), rule("percent", "percentage", Decimal("50"), 2, 2)],
    )
    assert result.allocations[1].requested_kobo == 5_000
    assert result.allocations[1].status == AllocationStatus.SKIPPED_INSUFFICIENT_FUNDS
    assert result.remaining_kobo == 2_000


def test_no_partial_fixed_allocation():
    result = calculate_split(500, [rule("rent", "fixed", 501, 1, 1)])
    assert result.allocations[0].requested_kobo == 501
    assert result.allocations[0].status == AllocationStatus.SKIPPED_INSUFFICIENT_FUNDS
    assert result.allocated_kobo == 0
    assert result.remaining_kobo == 500
    assert result.status == SplitStatus.FAILED


def test_invalid_salary_rejected():
    with pytest.raises(ValueError):
        calculate_split(0, [])


def test_invalid_priority_rejected():
    with pytest.raises(ValueError):
        calculate_split(1_000, [rule("bad", "fixed", 100, 11, 1)])


def test_allocations_never_exceed_salary():
    result = calculate_split(
        10_000,
        [rule("a", "fixed", 7_000, 1, 1), rule("b", "percentage", Decimal("50"), 2, 2)],
    )
    assert result.allocated_kobo <= result.salary_kobo
    assert result.allocated_kobo + result.remaining_kobo == result.salary_kobo



def test_available_funds_can_be_less_than_original_salary():
    result = calculate_split(
        10_000,
        [rule("percent", "percentage", Decimal("20"), 1, 1)],
        available_kobo=6_000,
    )
    assert result.allocations[0].requested_kobo == 2_000
    assert result.allocated_kobo == 2_000
    assert result.remaining_kobo == 4_000
    assert result.allocated_kobo + result.remaining_kobo == 6_000


def test_available_funds_cannot_exceed_original_salary():
    with pytest.raises(ValueError, match="Available funds"):
        calculate_split(10_000, [], available_kobo=10_001)
