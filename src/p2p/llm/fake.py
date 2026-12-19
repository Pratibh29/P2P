from collections.abc import Mapping, Sequence

from p2p.domain.models import PurchaseRequestSubmission


class FakeLLM:
    def extract_request(self, text: str) -> PurchaseRequestSubmission | None:
        return None

    def summarize_for_approver(
        self, draft: Mapping[str, object], decisions: Sequence[str]
    ) -> str:
        return "Approval summary: the draft total and supplier are shown in the record."

    def draft_justification(self, request: Mapping[str, object]) -> str:
        return "Business need confirmed by requester."
