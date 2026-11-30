"""Decimal helpers. All money/quantity maths goes through these."""
from decimal import ROUND_HALF_UP, Decimal

ZERO = Decimal("0")


def D(x) -> Decimal:
    return Decimal(str(x)) if x is not None else ZERO


def money(x) -> Decimal:
    return D(x).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def qty(x) -> Decimal:
    return D(x).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
