from fastapi import Request, Security
from fastapi.security import APIKeyHeader

from app.observability.tracing import span
from app.providers.base import ErrorCode, ProviderError
from app.security.security_audit import audit
from app.security.tenant_context import TenantContext

header = APIKeyHeader(name="X-API-Key", auto_error=False)


async def authenticate(request: Request, key: str | None = Security(header)) -> TenantContext:
    operation = request.scope["route"].name
    try:
        with span("authentication"):
            if not key or len(request.headers.getlist("x-api-key")) != 1:
                raise ProviderError(ErrorCode.UNAUTHENTICATED)
            context = request.app.state.registry.authenticate(key)
        with span("authorization"):
            request.app.state.registry.current(context)
    except ProviderError:
        audit("authenticate", "denied", operation=operation)
        raise ProviderError(ErrorCode.UNAUTHENTICATED) from None
    request.state.identity = context
    audit("authenticate", "allowed", context, operation=operation)
    return context
