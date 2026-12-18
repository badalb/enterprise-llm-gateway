from hashlib import sha256
from hmac import compare_digest
from pathlib import Path

from pydantic import Field, PositiveInt

from app.core.config import Settings
from app.governance.governance_models import GovernancePolicy
from app.models.chat import Contract
from app.models.registry import ModelRegistry
from app.providers.base import ErrorCode, ProviderError
from app.security.tenant_context import TenantContext

NAMES = {"engineering", "customer-support", "analytics"}


class TenantPolicy(Contract):
    enabled: bool
    principal: str = Field(min_length=1)
    scope: str = Field(min_length=1)
    version: str = Field(min_length=1)
    models: list[str] = Field(min_length=1)
    providers: list[str] = Field(min_length=1)
    concurrency: PositiveInt
    exact_cache: bool
    semantic_cache: bool
    fallback: bool
    governance: GovernancePolicy


class SecurityPolicy(Contract):
    global_concurrency: PositiveInt
    provider_concurrency: PositiveInt
    acquire_timeout: float = Field(gt=0, allow_inf_nan=False)
    queue_capacity: PositiveInt
    workers: PositiveInt
    retained_results: PositiveInt
    result_ttl: float = Field(gt=0, allow_inf_nan=False)
    tenants: dict[str, TenantPolicy]

    @classmethod
    def load(cls):
        path = Path(__file__).resolve().parents[2] / "configs/tenants.json"
        return cls.model_validate_json(path.read_bytes())


class TenantRegistry:
    def __init__(self, policy: SecurityPolicy, settings: Settings, models: ModelRegistry):
        if set(policy.tenants) != NAMES:
            raise ValueError("Missing or unexpected tenant")
        self.policy = policy
        self._keys = {}
        self.contexts = {}
        catalog = {m.model: m.provider for m in models.all_models()}
        for name, rule in policy.tenants.items():
            if (not set(rule.models) <= catalog.keys()
                    or not set(rule.providers) <= set(catalog.values())
                    or not any(catalog[m] in rule.providers for m in rule.models)):
                raise ValueError("Invalid tenant allowlist")
            secret = getattr(settings, name.replace("-", "_") + "_key")
            key = secret.get_secret_value() if secret else ""
            if key:
                digest = sha256(key.encode()).digest()
                if not key.isascii() or not key.isprintable() or key.strip() != key or digest in self._keys.values():
                    raise ValueError("Invalid or duplicate gateway credentials")
                self._keys[name] = digest
            self.contexts[name] = self._context(name, rule)

    @staticmethod
    def _context(name, rule):
        revision = sha256(rule.model_dump_json().encode()).hexdigest()
        return TenantContext(name, rule.principal, rule.scope, f"{rule.version}-{revision}")

    def authenticate(self, key: str) -> TenantContext:
        digest = sha256(key.encode()).digest()
        for name, expected in self._keys.items():
            if compare_digest(digest, expected):
                context = self.contexts[name]
                self.current(context)
                return context
        raise ProviderError(ErrorCode.UNAUTHENTICATED)

    def current(self, context: TenantContext) -> TenantPolicy:
        rule = self.policy.tenants.get(context.tenant)
        if (not rule or not rule.enabled or context.tenant not in self._keys
                or self.contexts.get(context.tenant) != context
                or self._context(context.tenant, rule) != context):
            raise ProviderError(ErrorCode.FORBIDDEN)
        return rule
