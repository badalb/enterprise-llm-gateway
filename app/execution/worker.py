import asyncio

from opentelemetry import trace
from app.observability.tracing import bind, span
from app.execution.job_models import JobState
from app.providers.base import ErrorCode, ProviderError


async def run(manager, job):
    parent = trace.set_span_in_context(trace.NonRecordingSpan(job.parent))
    with bind(manager.observer, job.request_id, job.view.job_id), span(
        "job.execute", parent=parent, kind=trace.SpanKind.CONSUMER
    ):
        return await manager.execute(job.owner, job.request)


async def worker(manager):
    while True:
        key = await manager.queue.get()
        job = manager.jobs[key]
        job.view.state = JobState.RUNNING
        if manager.observer:
            manager.observer.metrics.waits.append((manager.clock() - job.submitted) * 1000)
        task = asyncio.create_task(run(manager, job))
        manager.running[key] = task
        try:
            result = await task
        except asyncio.CancelledError:
            manager.finish(job, JobState.CANCELLED)
            if asyncio.current_task().cancelling():
                raise
        except ProviderError as exc:
            manager.finish(job, JobState.FAILED, error=exc.code)
        except Exception:
            manager.finish(job, JobState.FAILED, error=ErrorCode.PROVIDER_UNAVAILABLE)
        else:
            manager.finish(job, JobState.SUCCEEDED, result=result)
        finally:
            manager.running.pop(key, None)
            # Avoid retaining expired results in an idle worker frame.
            job = task = result = None
