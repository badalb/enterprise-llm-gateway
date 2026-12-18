import json
import logging

from opentelemetry import trace

logger = logging.getLogger("gateway.execution")


def event(name, request_id, outcome, *, job_id=None, attempt_id=None):
    context = trace.get_current_span().get_span_context()
    logger.info(json.dumps({
        "event": name, "outcome": outcome, "request_id": request_id,
        "trace_id": f"{context.trace_id:032x}", "job_id": job_id, "attempt_id": attempt_id,
    }))
