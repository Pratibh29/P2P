from hypothesis import given
from hypothesis import strategies as st

from p2p.domain.money import half_up_line_total


def test_half_up_line_total() -> None:
    assert half_up_line_total(1, 10_000) == 1
    assert half_up_line_total(12, 12_000_000) == 14400


@given(
    quantity=st.integers(min_value=1, max_value=1_000_000),
    price=st.integers(min_value=1, max_value=100_000_000_000),
)
def test_line_math_is_integer(quantity: int, price: int) -> None:
    result = half_up_line_total(quantity, price)
    assert isinstance(result, int)
    assert result >= 0
