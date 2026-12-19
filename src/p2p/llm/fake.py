from p2p.domain.models import PurchaseRequestInput


class FakeLLM:
    def extract_request(self, text: str) -> PurchaseRequestInput | None:
        return None

    def summarize_for_approver(self, draft: dict, decisions: list[str]) -> str:
        return "Approval summary: the draft total and supplier are shown in the record."

    def draft_justification(self, request: dict) -> str:
        return "Business need confirmed by requester."
