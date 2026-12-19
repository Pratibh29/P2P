from decimal import ROUND_HALF_UP, Decimal


def half_up_line_total(quantity: int, unit_price_micro: int) -> int:
    """Compute line value in minor units from quantity and unit price micros."""
    if type(quantity) is not int or quantity <= 0:
        raise ValueError("quantity must be a positive integer")
    if type(unit_price_micro) is not int or unit_price_micro <= 0:
        raise ValueError("unit_price_micro must be a positive integer")
    value = Decimal(quantity * unit_price_micro) / Decimal(10_000)
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def convert_minor(amount_minor: int, fx_rate_text: str) -> int:
    if type(amount_minor) is not int or amount_minor < 0:
        raise ValueError("amount_minor must be a non-negative integer")
    rate = Decimal(fx_rate_text)
    if not rate.is_finite() or rate <= 0:
        raise ValueError("FX rate must be a finite positive decimal string")
    return int((Decimal(amount_minor) * rate).quantize(Decimal(1), rounding=ROUND_HALF_UP))
