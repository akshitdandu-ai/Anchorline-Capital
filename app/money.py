from __future__ import annotations
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, getcontext

getcontext().prec = 28
D = Decimal
CENT = Decimal("0.01")
ZERO = Decimal("0")


def dec(v) -> Decimal:
    if v is None:
        return ZERO
    if isinstance(v, Decimal):
        return v
    return Decimal(str(v))


def q2(v: Decimal) -> Decimal:
    return v.quantize(CENT, rounding=ROUND_HALF_UP)


def floor_qty(v: Decimal, increment: Decimal = Decimal("1")) -> Decimal:
    """Floor to supported increment (whole shares by default; limit orders on whole shares)."""
    if v <= 0:
        return ZERO
    return (v / increment).to_integral_value(rounding=ROUND_DOWN) * increment
