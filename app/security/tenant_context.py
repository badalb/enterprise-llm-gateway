from dataclasses import dataclass


@dataclass(frozen=True)
class TenantContext:
    tenant: str
    principal: str
    scope: str
    policy_version: str
