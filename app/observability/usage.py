from decimal import Decimal


def usage_report(services):
    records = [r for service in services for r in service.governance.reservations()]
    outstanding = [r for r in records if r.status in {"RESERVED", "UNRESOLVED"}]
    unresolved = [r for r in outstanding if r.status == "UNRESOLVED"]
    metrics = [s.governance.metrics for s in services]
    return {
        "reservations": len(records),
        "estimated_tokens": sum(m.estimated_tokens for m in metrics),
        "known_tokens": sum(m.actual_tokens for m in metrics),
        "simulated_tokens": sum(m.simulated_tokens for m in metrics),
        "provider_reported_tokens": sum(m.actual_tokens - m.simulated_tokens for m in metrics),
        "estimated_usd": str(sum((m.estimated_cost for m in metrics), Decimal(0))),
        "known_usd": str(sum((m.actual_cost for m in metrics), Decimal(0))),
        "outstanding": len(outstanding),
        "held_tokens": sum(r.reserved_tokens for r in outstanding),
        "held_usd": str(sum((r.reserved_cost for r in outstanding), Decimal(0))),
        "unresolved": len(unresolved),
        "unresolved_usd": str(sum((r.reserved_cost for r in unresolved), Decimal(0))),
    }
