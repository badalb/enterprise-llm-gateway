from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic
from uuid import uuid4

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from app.observability.logging import event
from app.observability.metrics import GatewayMetrics

current = ContextVar("telemetry", default=None)
request_id = ContextVar("request_id", default=None)
job_id = ContextVar("job_id", default=None)


class Telemetry:
    def __init__(self, exporter=None, console=False):
        self.metrics = GatewayMetrics()
        self.provider = TracerProvider(resource=Resource.create({"service.name": "enterprise-llm-gateway"}),
                                       sampler=ALWAYS_ON, shutdown_on_exit=False)
        for sink in (exporter, ConsoleSpanExporter() if console else None):
            if sink is not None:
                self.provider.add_span_processor(SimpleSpanProcessor(sink))
        self.tracer = self.provider.get_tracer("gateway")


@contextmanager
def span(name, *, parent=None, kind=trace.SpanKind.INTERNAL, **attributes):
    observer = current.get()
    if observer is None:
        yield trace.INVALID_SPAN
        return
    ids = {"request.id": request_id.get(), "job.id": job_id.get()}
    with observer.tracer.start_as_current_span(
        name, context=parent, kind=kind, attributes={**{k: v for k, v in ids.items() if v}, **attributes},
        record_exception=False, set_status_on_exception=False,
    ) as active:
        try:
            yield active
        except BaseException:
            active.set_status(trace.StatusCode.ERROR)
            raise


@contextmanager
def bind(observer, rid, jid=None):
    tokens = [(var, var.set(value)) for var, value in
              ((current, observer), (request_id, rid), (job_id, jid))]
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


class RequestTracing:
    def __init__(self, app, observer):
        self.app, self.observer = app, observer

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started, status = monotonic(), 500
        rid = str(uuid4())
        # Extract trace context only, never baggage, credentials or arbitrary headers.
        carrier = {"traceparent": v.decode("latin1") for k, v in scope["headers"] if k == b"traceparent"}
        parent = TraceContextTextMapPropagator().extract(carrier)
        metrics = self.observer.metrics
        with bind(self.observer, rid), span("gateway.request", parent=parent, kind=trace.SpanKind.SERVER) as root:
            async def respond(message):
                nonlocal status
                if message["type"] == "http.response.start":
                    status = message["status"]
                    message.setdefault("headers", []).extend([
                        (b"x-request-id", rid.encode()),
                        (b"x-trace-id", f"{root.get_span_context().trace_id:032x}".encode()),
                    ])
                await send(message)

            try:
                await self.app(scope, receive, respond)
            finally:
                operation = getattr(scope.get("route"), "name", "unmatched")
                root.set_attribute("operation", operation)
                root.set_attribute("http.response.status_code", status)
                if status >= 400:
                    root.set_status(trace.StatusCode.ERROR)
                if status in (401, 403) or (status == 404 and operation in ("get_job", "cancel_job")):
                    metrics.denials += 1
                if scope["method"] == "POST" and scope["path"] in (
                    "/api/v1/chat/completions", "/api/v1/jobs"
                ) and status != 202:
                    metrics.finish(status == 200, monotonic() - started)
                event(operation, rid, status)
