from enum import StrEnum
from typing import Protocol

from app.models.chat import Completion, GatewayRequest, Usage


class ErrorCode(StrEnum):
    UNAUTHENTICATED = "UNAUTHENTICATED"
    FORBIDDEN = "FORBIDDEN"
    OVERLOADED = "OVERLOADED"
    JOB_NOT_FOUND = "JOB_NOT_FOUND"
    QUEUE_FULL = "QUEUE_FULL"
    REQUEST_RATE_LIMITED = "REQUEST_RATE_LIMITED"
    TOKEN_RATE_LIMITED = "TOKEN_RATE_LIMITED"
    REQUEST_EXCEEDS_TOKEN_CAPACITY = "REQUEST_EXCEEDS_TOKEN_CAPACITY"
    TOKEN_QUOTA_EXCEEDED = "TOKEN_QUOTA_EXCEEDED"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    NO_ELIGIBLE_MODEL = "NO_ELIGIBLE_MODEL"
    RATE_LIMITED = "RATE_LIMITED"
    TIMEOUT = "TIMEOUT"
    MODEL_NOT_FOUND = "MODEL_NOT_FOUND"
    INVALID_REQUEST = "INVALID_REQUEST"
    AUTHENTICATION_ERROR = "AUTHENTICATION_ERROR"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"


class ProviderError(Exception):
    def __init__(self, code: ErrorCode, retry_after: int | None = None, *, usage: Usage | None = None):
        self.usage = usage
        self.retry_after = retry_after
        self.code = code
        super().__init__(code.value)


class LLMProvider(Protocol):
    identifier: str

    async def complete(self, request: GatewayRequest) -> Completion: ...


class ProviderRegistry:
    def __init__(self):
        self._providers: dict[str, LLMProvider] = {}

    def register(self, provider: LLMProvider) -> None:
        if provider.identifier in self._providers:
            raise ValueError("Duplicate provider")
        self._providers[provider.identifier] = provider

    def get(self, identifier: str) -> LLMProvider:
        if identifier not in self._providers:
            raise ProviderError(ErrorCode.PROVIDER_UNAVAILABLE)
        return self._providers[identifier]
