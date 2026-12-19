import re
from decimal import Decimal, InvalidOperation

_NUMBER = re.compile(
    r"(?<![\w.-])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
    r"(?:[eE][-+]?\d+)?%?(?![\w])"
)


def _normalize_number(value: str) -> str:
    percent = value.endswith("%")
    numeric = value[:-1] if percent else value
    try:
        normalized = format(Decimal(numeric.replace(",", "")).normalize(), "f")
    except InvalidOperation as exc:
        raise ValueError(f"invalid numeric token: {value}") from exc
    return f"{normalized}%" if percent else normalized


def numeric_guard(text: str, allowed_numbers: set[str]) -> str:
    """Allow text only if every numeric token is present in the verified draft."""
    numbers = {_normalize_number(match) for match in _NUMBER.findall(text)}
    allowed = {_normalize_number(number) for number in allowed_numbers}
    if not numbers.issubset(allowed):
        return "Summary unavailable: narrative contains unverified numbers."
    return text
