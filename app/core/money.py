from decimal import Decimal, ROUND_HALF_UP


def naira_to_kobo(value: str | int | Decimal) -> int:
    """Convert a naira amount to integer kobo without binary floating-point."""
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0:
        raise ValueError("Amount must be a finite, non-negative value")
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def percentage_of(amount_kobo: int, percentage: Decimal) -> int:
    """Calculate a percentage of the original amount, rounded half-up to kobo."""
    if amount_kobo < 0 or not percentage.is_finite() or percentage < 0 or percentage > 100:
        raise ValueError("Invalid amount or percentage")
    result = (Decimal(amount_kobo) * percentage / Decimal(100))
    return int(result.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
