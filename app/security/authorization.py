from fastapi.responses import JSONResponse

from app.models.registry import ModelRegistry
from app.providers.base import ErrorCode, ProviderError
from app.security.tenant_registry import TenantPolicy


class AuthorizedModels(ModelRegistry):
    """Expose only the intersection of tenant grants and the global catalog."""

    def __init__(self, catalog: ModelRegistry, rule: TenantPolicy):
        self.catalog = catalog
        self.rule = rule

    def permits(self, model):
        return model.model in self.rule.models and model.provider in self.rule.providers

    def all_models(self):
        return [m for m in self.catalog.all_models() if self.permits(m)]

    def enabled(self):
        return [m for m in self.all_models() if m.enabled]

    def resolve(self, name):
        model = self.catalog.resolve(name)
        if not self.permits(model):
            raise ProviderError(ErrorCode.FORBIDDEN)
        return model


class BodyLimit:
    """Bound JSON bodies before FastAPI parses them, including chunked uploads."""

    def __init__(self, app, limit=131072):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > self.limit:
                response = JSONResponse({"error": {"code": "REQUEST_TOO_LARGE"}}, status_code=413)
                return await response(scope, receive, send)
            body.extend(chunk)
            if not message.get("more_body"):
                break

        async def replay():
            nonlocal body
            if body is None:
                return await receive()
            payload, body = bytes(body), None
            return {"type": "http.request", "body": payload}

        await self.app(scope, replay, send)
