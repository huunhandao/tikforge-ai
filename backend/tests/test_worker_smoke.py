from types import SimpleNamespace
import pytest

from app.models.video_job import JobStatus
from app.tasks import video_tasks


class _QueryStub:
    def __init__(self, job):
        self.job = job

    def filter(self, *_args, **_kwargs):
        return self

    def first(self):
        return self.job


class _SessionStub:
    def __init__(self, job):
        self.job = job
        self.committed = 0
        self.rolled_back = 0
        self.closed = False

    def query(self, *_args, **_kwargs):
        return _QueryStub(self.job)

    def commit(self):
        self.committed += 1

    def rollback(self):
        self.rolled_back += 1

    def close(self):
        self.closed = True


def test_generate_video_success_updates_telemetry(monkeypatch):
    job = SimpleNamespace(
        id="job-1",
        status=JobStatus.queued,
        current_step=None,
        started_at=None,
        finished_at=None,
        duration_ms=None,
        provider_cost_estimate=None,
        result_payload=None,
        error_message=None,
    )
    session = _SessionStub(job)

    monkeypatch.setattr(video_tasks, "SessionLocal", lambda: session)
    monkeypatch.setattr(
        video_tasks,
        "_run_pipeline_steps",
        lambda product_link, niche: {
            "status": "completed", "niche": niche, "product_link": product_link},
    )

    monkeypatch.setattr(video_tasks, "_get_task_retries", lambda _task: 0)

    result = video_tasks.generate_video.run(
        "job-1", "https://example.com/p/1", "beauty")

    assert result["status"] == "completed"
    assert result["retry_attempts"] == 0
    assert job.status == JobStatus.completed
    assert job.current_step == "pipeline_completed"
    assert job.started_at is not None
    assert job.finished_at is not None
    assert isinstance(job.duration_ms, int)
    assert job.provider_cost_estimate == 0.0
    assert session.committed >= 2
    assert session.closed is True


def test_generate_video_failure_marks_job_failed(monkeypatch):
    job = SimpleNamespace(
        id="job-2",
        status=JobStatus.queued,
        current_step=None,
        started_at=None,
        finished_at=None,
        duration_ms=None,
        provider_cost_estimate=None,
        result_payload=None,
        error_message=None,
    )
    session = _SessionStub(job)

    monkeypatch.setattr(video_tasks, "SessionLocal", lambda: session)
    monkeypatch.setattr(
        video_tasks,
        "_get_task_retries",
        lambda _task: video_tasks.MAX_RETRIES,
    )

    def _raise(*_args, **_kwargs):
        raise RuntimeError("pipeline error")

    monkeypatch.setattr(video_tasks, "_run_pipeline_steps", _raise)

    with pytest.raises(RuntimeError, match="pipeline error"):
        video_tasks.generate_video.run(
            "job-2", "https://example.com/p/2", "beauty")

    assert job.status == JobStatus.failed
    assert job.current_step == "pipeline_failed"
    assert job.started_at is not None
    assert job.finished_at is not None
    assert isinstance(job.duration_ms, int)
    assert job.error_message == "Failed after 3 retries: pipeline error"
    assert session.rolled_back == 1
    assert session.closed is True


def test_generate_video_retry_marks_processing_and_retries(monkeypatch):
    job = SimpleNamespace(
        id="job-3",
        status=JobStatus.queued,
        current_step=None,
        started_at=None,
        finished_at=None,
        duration_ms=None,
        provider_cost_estimate=None,
        result_payload=None,
        error_message=None,
    )
    session = _SessionStub(job)

    monkeypatch.setattr(video_tasks, "SessionLocal", lambda: session)

    def _raise(*_args, **_kwargs):
        raise RuntimeError("temporary provider timeout")

    monkeypatch.setattr(video_tasks, "_run_pipeline_steps", _raise)

    class RetrySignal(Exception):
        pass

    def _retry_stub(*_args, **kwargs):
        raise RetrySignal(kwargs.get("countdown"))

    monkeypatch.setattr(video_tasks, "_get_task_retries", lambda _task: 1)
    monkeypatch.setattr(
        video_tasks.generate_video,
        "retry",
        _retry_stub,
        raising=False,
    )

    with pytest.raises(RetrySignal):
        video_tasks.generate_video.run(
            "job-3", "https://example.com/p/3", "beauty")

    assert job.status == JobStatus.processing
    assert job.current_step == "pipeline_retrying"
    assert job.error_message is not None
    assert "Retry 2/3" in job.error_message
    assert job.finished_at is None
    assert session.rolled_back == 1
    assert session.committed >= 2
    assert session.closed is True
