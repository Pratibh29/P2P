def split_po_detected(request_total_minor: int, aggregate_total_minor: int) -> bool:
    return aggregate_total_minor > request_total_minor
