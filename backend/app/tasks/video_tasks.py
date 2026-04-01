import time
from datetime import datetime, timezone

from celery.utils.log import get_task_logger

from app.celery_app import celery_app
from app.core.config import settings
from app.db.session import SessionLocal
from app.models.video_job import JobStatus, VideoJob

logger = get_task_logger(__name__)
MAX_RETRIES = settings.celery_task_max_retries
RETRY_BASE_DELAY_SECONDS = settings.celery_retry_base_delay_seconds


def _run_pipeline_steps(product_link: str, niche: str) -> dict:
    # Placeholder work simulation for async pipeline.
    time.sleep(2)
    return {
        "status": "completed",
        "product_link": product_link,
        "niche": niche,
        "message": "Video job accepted and processed in worker.",
    }


def _get_task_retries(task) -> int:
    request = getattr(task, "request", None)
    retries = getattr(request, "retries", 0)
    return int(retries)


def _retry_task(task, exc: Exception, retries_done: int):
    retry_countdown = RETRY_BASE_DELAY_SECONDS * (2 ** retries_done)
    return task.retry(exc=exc, countdown=retry_countdown)


@celery_app.task(name="tasks.generate_video", bind=True, max_retries=MAX_RETRIES)
def generate_video(self, job_id: str, product_link: str, niche: str) -> dict:
    logger.info("Start generate video for link=%s niche=%s",
                product_link, niche)

    db = SessionLocal()
    started_epoch = time.perf_counter()
    try:
        retries_done = _get_task_retries(self)

        job = db.query(VideoJob).filter(VideoJob.id == job_id).first()
        if job:
            job.status = JobStatus.processing
            job.current_step = "pipeline_started"
            job.started_at = datetime.now(timezone.utc)
            job.error_message = None
            db.commit()

        payload = _run_pipeline_steps(product_link=product_link, niche=niche)
        payload["retry_attempts"] = retries_done

        if job:
            job.status = JobStatus.completed
            job.current_step = "pipeline_completed"
            job.finished_at = datetime.now(timezone.utc)
            job.duration_ms = int((time.perf_counter() - started_epoch) * 1000)
            job.provider_cost_estimate = 0.0
            job.result_payload = payload
            db.commit()

        return payload
    except Exception as exc:
        db.rollback()
        job = db.query(VideoJob).filter(VideoJob.id == job_id).first()

        retries_done = _get_task_retries(self)
        if retries_done < MAX_RETRIES:
            if job:
                job.status = JobStatus.processing
                job.current_step = "pipeline_retrying"
                if job.started_at is None:
                    job.started_at = datetime.now(timezone.utc)
                job.error_message = f"Retry {retries_done + 1}/{MAX_RETRIES}: {exc}"
                db.commit()
            raise _retry_task(self, exc, retries_done)

        if job:
            job.status = JobStatus.failed
            job.current_step = "pipeline_failed"
            if job.started_at is None:
                job.started_at = datetime.now(timezone.utc)
            job.finished_at = datetime.now(timezone.utc)
            job.duration_ms = int((time.perf_counter() - started_epoch) * 1000)
            job.error_message = f"Failed after {retries_done} retries: {exc}"
            db.commit()
        raise
    finally:
        db.close()
