def is_unacknowledged_duplicate(candidate_request_id: str | None,
                                acknowledged_request_id: str | None) -> bool:
    return candidate_request_id is not None and candidate_request_id != acknowledged_request_id
