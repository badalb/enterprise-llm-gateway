import asyncio
from collections import deque
from time import monotonic
from uuid import uuid4

from opentelemetry import trace
from app.observability.tracing import request_id
from app.execution.job_models import Job, JobState, JobView
from app.execution.job_queue import JobQueue
from app.execution.worker import worker
from app.providers.base import ErrorCode, ProviderError
from app.security.security_audit import audit


class JobManager:
    def __init__(self, policy, execute, clock=monotonic, observer=None):
        self.observer = observer
        self.policy, self.execute, self.clock = policy, execute, clock
        self.queue = JobQueue(policy.queue_capacity)
        self.jobs: dict[str, Job] = {}
        self.running = {}
        self.terminal = deque()
        self.workers = []

    def start(self):
        if not self.workers:
            self.workers = [asyncio.create_task(worker(self)) for _ in range(self.policy.workers)]

    async def stop(self):
        for key in list(self.queue.pending):
            self.cancel(self.jobs[key].owner, key)
        for task in self.workers:
            task.cancel()
        await asyncio.gather(*self.workers, return_exceptions=True)
        self.workers.clear()

    def purge(self):
        while self.terminal and (len(self.terminal) > self.policy.retained_results
                                 or self.jobs[self.terminal[0]].expires <= self.clock()):
            del self.jobs[self.terminal.popleft()]

    def submit(self, owner, request):
        self.purge()
        key = str(uuid4())
        self.queue.put(key)
        view = JobView(job_id=key, state=JobState.QUEUED)
        parent = trace.get_current_span()
        parent.set_attribute("job.id", key)
        self.jobs[key] = Job(owner, view, request, self.clock(), request_id.get() or str(uuid4()),
                             parent.get_span_context())
        audit("job", view.state, owner)
        return view.model_copy()

    def get(self, owner, key):
        self.purge()
        job = self.jobs.get(key)
        if job is None or job.owner != owner:
            raise ProviderError(ErrorCode.JOB_NOT_FOUND)
        return job.view.model_copy()

    def cancel(self, owner, key):
        view = self.get(owner, key)
        if view.state == JobState.QUEUED:
            self.queue.remove(key)
            self.finish(self.jobs[key], JobState.CANCELLED)
        elif view.state == JobState.RUNNING:
            self.running[key].cancel()
        return self.get(owner, key)

    def finish(self, job, state, result=None, error=None):
        if self.observer:
            metrics = self.observer.metrics
            metrics.jobs[state.value] += 1
            metrics.finish(state == JobState.SUCCEEDED, self.clock() - job.submitted)
        job.request = None
        job.view = JobView(job_id=job.view.job_id, state=state, result=result, error=error)
        job.expires = self.clock() + self.policy.result_ttl
        self.terminal.append(job.view.job_id)
        self.purge()
        audit("job", state, job.owner)
