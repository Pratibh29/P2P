from collections.abc import Sequence

from p2p.llm.anthropic import AnthropicLLM, MessageResponse, TextBlock
from p2p.llm.numeric_guard import numeric_guard


class StubTextBlock:
    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text


class StubResponse:
    def __init__(self, text: str) -> None:
        self.content: Sequence[TextBlock] = [StubTextBlock(text)]


class StubMessages:
    def __init__(self, responses: list[str]) -> None:
        self._responses = iter(responses)

    def create(self, **kwargs) -> MessageResponse:
        return StubResponse(next(self._responses))


class StubClient:
    def __init__(self, responses: list[str]) -> None:
        self.messages = StubMessages(responses)


def test_numeric_guard_normalizes_grouped_and_decimal_values() -> None:
    assert numeric_guard("Quantity 2; total $1,200.00", {"2", "1200"}) == (
        "Quantity 2; total $1,200.00"
    )
    assert numeric_guard("Total 1,200.01", {"1200"}) == (
        "Summary unavailable: narrative contains unverified numbers."
    )


def test_anthropic_adapter_validates_extraction_and_guards_summary_numbers() -> None:
    llm = AnthropicLLM(
        StubClient([
            '{"cost_center":"CC-100","sku":"LAP-14","quantity":2}',
            "The draft contains 2 units with a total of 1,200 minor units.",
            "The delivery is guaranteed in 7 days.",
        ]),
        model="test-model",
    )
    extracted = llm.extract_request("two laptops for CC-100")
    assert extracted is not None
    assert extracted.quantity == 2
    assert "requester" not in extracted.model_dump()

    summary = llm.summarize_for_approver(
        {"quantity": 2, "total_minor": 1200}, ["PRICE-001"],
    )
    assert summary.startswith("The draft contains")

    justification = llm.draft_justification({"quantity": 2})
    assert justification == "Summary unavailable: narrative contains unverified numbers."
