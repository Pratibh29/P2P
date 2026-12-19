from decimal import ROUND_HALF_UP, Decimal


def half_up_line_total(quantity: int, unit_price_micro: int) -> int:
    """Compute line value in minor units from quantity and unit price micros."""
    value = Decimal(quantity * unit_price_micro) / Decimal(10_000)
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def convert_minor(amount_minor: int, fx_rate_text: str) -> int:
    return int((Decimal(amount_minor) * Decimal(fx_rate_text)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
