from collections.abc import Mapping, Sequence
from typing import Protocol

from p2p.domain.models import PurchaseRequestSubmission


class LLMPort(Protocol):
    def extract_request(self, text: str) -> PurchaseRequestSubmission | None: ...

    def summarize_for_approver(
        self, draft: Mapping[str, object], decisions: Sequence[str]
    ) -> str: ...

    def draft_justification(self, request: Mapping[str, object]) -> str: ...
