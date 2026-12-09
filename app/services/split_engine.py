from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from app.core.money import percentage_of


class AllocationStatus(StrEnum):
    READY = "ready"
    SKIPPED_INSUFFICIENT_FUNDS = "skipped_insufficient_funds"


class SplitStatus(StrEnum):
    SUCCESSFUL = "successful"
    PARTIALLY_COMPLETED = "partially_completed"
    FAILED = "failed"


@dataclass(frozen=True)
class SplitRule:
    id: str
    name: str
    destination_type: Literal["wallet", "beneficiary"]
    destination_id: str
    method: Literal["fixed", "percentage"]
    value: int | Decimal
    priority: int
    created_order: int


@dataclass(frozen=True)
class Allocation:
    rule_id: str
    destination_type: str
    destination_id: str
    requested_kobo: int
    available_kobo: int
    status: AllocationStatus
    priority: int


@dataclass(frozen=True)
class SplitResult:
    salary_kobo: int
    allocations: tuple[Allocation, ...]
    allocated_kobo: int
    remaining_kobo: int
    status: SplitStatus


def calculate_split(
    salary_kobo: int, rules: list[SplitRule], *, available_kobo: int | None = None
) -> SplitResult:
    """Evaluate rules in priority order using the original salary as percentage base.

    A rule either receives its full requested amount or is skipped. The engine
    never partially fulfils a rule and never allocates more than available funds.
    """
    if salary_kobo <= 0:
        raise ValueError("Salary must be greater than zero")

    initial_available = salary_kobo if available_kobo is None else available_kobo
    if (
        isinstance(initial_available, bool)
        or not isinstance(initial_available, int)
        or initial_available < 0
        or initial_available > salary_kobo
    ):
        raise ValueError("Available funds must be between zero and the original salary amount")

    ordered = sorted(rules, key=lambda rule: (rule.priority, rule.created_order))
    remaining = initial_available
    allocations: list[Allocation] = []
    successful = 0

    for rule in ordered:
        if not 1 <= rule.priority <= 10:
            raise ValueError(f"Rule {rule.id} priority must be between 1 and 10")

        if rule.method == "fixed":
            if isinstance(rule.value, bool) or int(rule.value) != rule.value or int(rule.value) <= 0:
                raise ValueError(f"Rule {rule.id} fixed amount must be positive integer kobo")
            requested = int(rule.value)
        else:
            percentage = Decimal(str(rule.value))
            if not percentage.is_finite() or percentage <= 0 or percentage > 100:
                raise ValueError(f"Rule {rule.id} percentage must be greater than 0 and at most 100")
            requested = percentage_of(salary_kobo, percentage)

        available_before = remaining
        if requested <= 0:
            raise ValueError(f"Rule {rule.id} rounds to zero kobo")

        if requested <= available_before:
            status = AllocationStatus.READY
            successful += 1
            remaining -= requested
        else:
            status = AllocationStatus.SKIPPED_INSUFFICIENT_FUNDS

        allocations.append(
            Allocation(
                rule_id=rule.id,
                destination_type=rule.destination_type,
                destination_id=rule.destination_id,
                requested_kobo=requested,
                available_kobo=available_before,
                status=status,
                priority=rule.priority,
            )
        )

    allocated = initial_available - remaining
    skipped = any(a.status == AllocationStatus.SKIPPED_INSUFFICIENT_FUNDS for a in allocations)
    if successful and skipped:
        status = SplitStatus.PARTIALLY_COMPLETED
    elif successful:
        status = SplitStatus.SUCCESSFUL
    else:
        status = SplitStatus.FAILED

    return SplitResult(
        salary_kobo=salary_kobo,
        allocations=tuple(allocations),
        allocated_kobo=allocated,
        remaining_kobo=remaining,
        status=status,
    )
