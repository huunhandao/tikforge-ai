from typing import Any
from datetime import datetime

from pydantic import BaseModel, Field, HttpUrl


class VideoJobRequest(BaseModel):
    product_link: HttpUrl
    niche: str


class VideoJobResponse(BaseModel):
    job_id: str
    task_id: str
    status: str


class BatchVideoJobRequest(BaseModel):
    csv_url: HttpUrl
    default_niche: str | None = None
    idempotency_key: str | None = None


class BatchAcceptedJob(BaseModel):
    line_number: int
    job_id: str
    task_id: str
    status: str
    reused: bool = False


class BatchRejectedJob(BaseModel):
    line_number: int
    error: str
    product_link: str | None = None


class BatchVideoJobResponse(BaseModel):
    accepted_count: int
    rejected_count: int
    created_count: int = 0
    reused_count: int = 0
    jobs: list[BatchAcceptedJob] = Field(default_factory=list)
    rejected: list[BatchRejectedJob] = Field(default_factory=list)


class VideoJobStatusResponse(BaseModel):
    job_id: str
    task_id: str
    status: str
    current_step: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    provider_cost_estimate: float | None = None
    result: dict[str, Any] | None = None
    error: str | None = None


class FailReasonStat(BaseModel):
    reason: str
    count: int


class NicheStat(BaseModel):
    niche: str
    total_jobs: int
    completed_jobs: int
    failed_jobs: int


class DashboardSummaryResponse(BaseModel):
    window_hours: int | None = None
    total_jobs: int
    queued_jobs: int
    processing_jobs: int
    completed_jobs: int
    failed_jobs: int
    median_duration_ms: int | None = None
    top_fail_reasons: list[FailReasonStat] = Field(default_factory=list)
    retrying_jobs: int = 0
    completed_with_retry_jobs: int = 0
    failed_after_retries_jobs: int = 0
    retry_attempted_jobs: int = 0
    retry_rate: float | None = None
    top_niches: list[NicheStat] = Field(default_factory=list)


class CredentialServiceCheck(BaseModel):
    service: str
    status: str
    severity: str
    required_fields: int
    configured_fields: int
    missing_fields: list[str] = Field(default_factory=list)
    masked_values: dict[str, str] = Field(default_factory=dict)


class IntegrationCredentialCheckResponse(BaseModel):
    overall_status: str
    checked_at: datetime
    services: list[CredentialServiceCheck] = Field(default_factory=list)
    missing_env_vars: list[str] = Field(default_factory=list)
    env_export_snippet: str = ""
