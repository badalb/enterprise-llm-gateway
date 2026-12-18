import logging

from opentelemetry import trace

from app.observability.tracing import request_id

from app.security.tenant_context import TenantContext

logger = logging.getLogger("gateway.audit")


def audit(event: str, outcome: str, context: TenantContext | None = None, *, operation=None):
    # Only server-controlled labels. Never attach request objects or exception text.
    logger.info("security", extra={
        "event": event, "outcome": outcome, "operation": operation,
        "tenant": context.tenant if context else None,
        "request_id": request_id.get(),
        "trace_id": f"{trace.get_current_span().get_span_context().trace_id:032x}",
    })
