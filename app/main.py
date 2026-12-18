from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.observability.tracing import RequestTracing, Telemetry, span
from app.core.config import Settings
from app.execution.concurrency_manager import ConcurrencyManager
from app.execution.job_manager import JobManager
from app.execution.job_models import JobView
from app.governance.governance_models import GovernancePolicy
from app.governance.governance_service import GovernanceService
from app.security.authentication import authenticate
from app.security.authorization import AuthorizedModels, BodyLimit
from app.security.security_audit import audit
from app.security.tenant_context import TenantContext
from app.security.tenant_registry import SecurityPolicy, TenantRegistry
from app.gateway.service import GatewayService
from app.models.chat import GatewayRequest, GatewayResponse
from app.models.registry import Model, ModelRegistry
from app.providers.base import ErrorCode, ProviderError, ProviderRegistry
from app.providers.mock import MockAnthropicProvider, MockLocalProvider, MockOpenAIProvider


routes = APIRouter()
Identity = Annotated[TenantContext, Depends(authenticate)]


STATUS = {
    ErrorCode.UNAUTHENTICATED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.OVERLOADED: 503,
    ErrorCode.JOB_NOT_FOUND: 404,
    ErrorCode.QUEUE_FULL: 503,
    ErrorCode.REQUEST_RATE_LIMITED: 429,
    ErrorCode.TOKEN_RATE_LIMITED: 429,
    ErrorCode.REQUEST_EXCEEDS_TOKEN_CAPACITY: 422,
    ErrorCode.TOKEN_QUOTA_EXCEEDED: 429,
    ErrorCode.BUDGET_EXCEEDED: 429,
    ErrorCode.NO_ELIGIBLE_MODEL: 422,
    ErrorCode.INVALID_REQUEST: 400,
    ErrorCode.MODEL_NOT_FOUND: 404,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.AUTHENTICATION_ERROR: 502,
    ErrorCode.PROVIDER_UNAVAILABLE: 503,
    ErrorCode.TIMEOUT: 504,
}


async def handle_error(request: Request, exc: Exception):
    code = exc.code if isinstance(exc, ProviderError) else ErrorCode.INVALID_REQUEST
    audit("rejection", code, getattr(request.state, "identity", None))
    headers = {}
    if isinstance(exc, ProviderError) and exc.retry_after:
        headers["Retry-After"] = str(exc.retry_after)
    return JSONResponse({"error": {"code": code}}, status_code=STATUS[code], headers=headers)


@routes.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@routes.get("/api/v1/models")
async def models(http: Request, context: Identity) -> list[Model]:
    return http.app.state.gateways[context.tenant].models.enabled()


@routes.post("/api/v1/chat/completions")
async def complete(http: Request, request: GatewayRequest, context: Identity) -> GatewayResponse:
    return await http.app.state.gateways[context.tenant].complete(request)


@routes.post("/api/v1/jobs", status_code=202, response_model_exclude_none=True)
async def submit(http: Request, request: GatewayRequest, context: Identity) -> JobView:
    service = http.app.state.gateways[context.tenant]
    service.submit(request)
    with span("routing.preflight"):
        service.router.route(request, service.models)
    jobs = getattr(http.app.state, "jobs", None)
    if not jobs or not jobs.workers:
        raise ProviderError(ErrorCode.OVERLOADED)
    return jobs.submit(context, request)


@routes.get("/api/v1/jobs/{job_id}", response_model_exclude_none=True)
async def get_job(job_id: str, http: Request, context: Identity) -> JobView:
    if not getattr(http.app.state, "jobs", None):
        raise ProviderError(ErrorCode.JOB_NOT_FOUND)
    return http.app.state.jobs.get(context, job_id)


@routes.delete("/api/v1/jobs/{job_id}", response_model_exclude_none=True)
async def cancel_job(job_id: str, http: Request, context: Identity) -> JobView:
    if not getattr(http.app.state, "jobs", None):
        raise ProviderError(ErrorCode.JOB_NOT_FOUND)
    return http.app.state.jobs.cancel(context, job_id)


def create_app(settings=None, policy=None, exporter=None):
    settings = settings or Settings()

    async def run_job(owner, request):
        with span("authorization.revalidate"):
            registry.current(owner)
        return await gateways[owner.tenant].complete(request, submitted=True)

    @asynccontextmanager
    async def lifespan(app):
        jobs = app.state.jobs = JobManager(policy, run_job, observer=observer)
        jobs.start()
        try:
            yield
        finally:
            await jobs.stop()
            observer.provider.force_flush()

    app = FastAPI(title="Enterprise LLM Gateway", lifespan=lifespan,
                  description="Custom mock API. Not fully OpenAI-compatible.")
    app.add_middleware(BodyLimit)
    observer = app.state.telemetry = Telemetry(exporter, settings.trace_console)
    app.add_middleware(RequestTracing, observer=observer)
    app.include_router(routes)
    app.add_exception_handler(RequestValidationError, handle_error)
    app.add_exception_handler(ProviderError, handle_error)
    catalog = ModelRegistry()
    policy = policy or SecurityPolicy.load()
    registry = app.state.registry = TenantRegistry(policy, settings, catalog)
    concurrency = ConcurrencyManager(
        policy.global_concurrency, {name: rule.concurrency for name, rule in policy.tenants.items()},
        policy.provider_concurrency, policy.acquire_timeout,
    )
    providers = ProviderRegistry()
    for adapter in (MockLocalProvider(), MockOpenAIProvider(), MockAnthropicProvider()):
        providers.register(adapter)

    def build_gateway(name):
        rule = policy.tenants[name]
        service = GatewayService(AuthorizedModels(catalog, rule), providers)
        service.registry = registry
        service.context = registry.contexts[name]
        service.concurrency = concurrency
        service.allow_fallback = rule.fallback
        service.cache.policy.exact_enabled &= rule.exact_cache
        service.cache.policy.semantic_enabled &= rule.semantic_cache
        ceilings = GovernancePolicy.load()
        limits = {field: min(value, getattr(ceilings, field))
                  for field, value in rule.governance.model_dump().items()}
        service.governance = GovernanceService(GovernancePolicy(**limits), scope=name)
        return service

    gateways = {name: build_gateway(name) for name in policy.tenants}
    app.state.gateways = gateways
    app.state.providers = providers
    app.state.catalog = catalog
    app.state.concurrency = concurrency
    app.state.build_gateway = build_gateway
    return app


app = create_app()
registry = app.state.registry
policy = registry.policy
providers = app.state.providers
catalog = app.state.catalog
gateways = app.state.gateways
build_gateway = app.state.build_gateway
