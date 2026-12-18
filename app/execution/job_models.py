from dataclasses import dataclass, field
from enum import StrEnum

from opentelemetry.trace import SpanContext

from app.models.chat import Contract, GatewayRequest, GatewayResponse
from app.providers.base import ErrorCode
from app.security.tenant_context import TenantContext


class JobState(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class JobView(Contract):
    job_id: str
    state: JobState
    result: GatewayResponse | None = None
    error: ErrorCode | None = None


@dataclass
class Job:
    owner: TenantContext
    view: JobView
    request: GatewayRequest | None = field(repr=False)
    submitted: float
    request_id: str
    parent: SpanContext
    expires: float | None = None
