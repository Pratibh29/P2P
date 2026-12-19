import re


def numeric_guard(text: str, allowed_numbers: set[str]) -> str:
    """Allow text only if every numeric token is present in the verified draft."""
    numbers = set(re.findall(r"-?\d+(?:\.\d+)?", text))
    if not numbers.issubset(allowed_numbers):
        return "Summary unavailable: narrative contains unverified numbers."
    return text
