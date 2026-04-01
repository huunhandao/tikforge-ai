import uuid
import csv
import io
import hashlib
import html
import json
import base64
import os
from datetime import datetime, timedelta, timezone
from statistics import median
from urllib.error import URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import HttpUrl, TypeAdapter, ValidationError
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.models.video_job import JobStatus, VideoJob
from app.schemas.video import (
    BatchVideoJobRequest,
    BatchVideoJobResponse,
    DashboardSummaryResponse,
    IntegrationCredentialCheckResponse,
    VideoJobRequest,
    VideoJobResponse,
    VideoJobStatusResponse,
)
from app.tasks.video_tasks import generate_video

router = APIRouter(prefix="/api", tags=["video-jobs"])
auth_router = APIRouter(tags=["oauth"])
MAX_BATCH_ROWS = 100
_http_url_adapter = TypeAdapter(HttpUrl)
SORTABLE_JOB_FIELDS = {
    "created_at": VideoJob.created_at,
    "duration_ms": VideoJob.duration_ms,
    "status": VideoJob.status,
}


def _build_batch_task_id(
    *,
    csv_url: str,
    idempotency_key: str | None,
    line_number: int,
    product_link: str,
    niche: str,
) -> str:
    seed = idempotency_key.strip() if idempotency_key else csv_url
    raw = f"{seed}|{line_number}|{product_link}|{niche}"
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:32]
    return f"batch-{digest}"


def _find_job_by_task_id(db: Session, task_id: str) -> VideoJob | None:
    return db.query(VideoJob).filter(VideoJob.task_id == task_id).first()


def _apply_dashboard_window(query, cutoff: datetime | None):
    if cutoff is None:
        return query
    return query.filter(VideoJob.created_at >= cutoff)


def _build_cutoff(window_hours: int | None) -> datetime | None:
    if window_hours is None:
        return None
    return datetime.now(timezone.utc) - timedelta(hours=window_hours)


def _apply_job_filters(query, *, cutoff: datetime | None, status: JobStatus | None, current_step: str | None, niche: str | None):
    query = _apply_dashboard_window(query, cutoff)
    if status is not None:
        query = query.filter(VideoJob.status == status)
    if current_step:
        query = query.filter(VideoJob.current_step == current_step)
    if niche:
        query = query.filter(VideoJob.niche == niche)
    return query


def _build_jobs_query(
    db: Session,
    *,
    status: JobStatus | None,
    window_hours: int | None,
    current_step: str | None,
    niche: str | None,
):
    cutoff = _build_cutoff(window_hours)
    return _apply_job_filters(
        db.query(VideoJob),
        cutoff=cutoff,
        status=status,
        current_step=current_step,
        niche=niche,
    )


def _get_top_niche_stats(
    db: Session,
    *,
    status: JobStatus | None,
    window_hours: int | None,
    current_step: str | None,
    niche: str | None,
    limit: int = 5,
):
    cutoff = _build_cutoff(window_hours)
    rows = (
        _apply_job_filters(
            db.query(
                VideoJob.niche,
                func.count(VideoJob.id).label("total_jobs"),
                func.sum(case((VideoJob.status == JobStatus.completed, 1), else_=0)).label(
                    "completed_jobs"),
                func.sum(case((VideoJob.status == JobStatus.failed, 1), else_=0)).label(
                    "failed_jobs"),
            ),
            cutoff=cutoff,
            status=status,
            current_step=current_step,
            niche=niche,
        )
        .group_by(VideoJob.niche)
        .order_by(func.count(VideoJob.id).desc(), VideoJob.niche.asc())
        .limit(limit)
        .all()
    )
    return [
        {
            "niche": str(niche_name),
            "total_jobs": int(total or 0),
            "completed_jobs": int(completed or 0),
            "failed_jobs": int(failed or 0),
        }
        for niche_name, total, completed, failed in rows
        if niche_name
    ]


def _apply_jobs_sort(query, *, sort_by: str, sort_order: str):
    column = SORTABLE_JOB_FIELDS[sort_by]
    ordered_column = column.asc() if sort_order == "asc" else column.desc()
    return query.order_by(ordered_column.nullslast())


def _is_configured(value: str | None) -> bool:
    return bool(value and value.strip())


def _mask_secret(value: str | None) -> str:
    if not value:
        return ""
    value = value.strip()
    if not value:
        return ""
    if len(value) <= 4:
        return "*" * len(value)
    return f"{value[:2]}{'*' * (len(value) - 4)}{value[-2:]}"


def _credential_severity(service_name: str, missing_fields: list[str]) -> str:
    if not missing_fields:
        return "ok"
    critical_services = {"tiktok", "storage_provider"}
    return "critical" if service_name in critical_services else "warn"


def _format_masked_values(masked_values: dict[str, str]) -> str:
    if not masked_values:
        return "-"
    return ", ".join(f"{key}={value}" for key, value in masked_values.items())


def _extract_tiktok_token_payload(raw_payload: dict) -> dict:
    """Handle both flat and nested TikTok token response formats."""
    data = raw_payload.get("data") if isinstance(raw_payload, dict) else None
    if isinstance(data, dict):
        return data
    return raw_payload if isinstance(raw_payload, dict) else {}


def _generate_pkce_pair() -> tuple[str, str]:
    """Generate PKCE code_verifier and S256 code_challenge."""
    code_verifier = base64.urlsafe_b64encode(
        os.urandom(64)).decode("utf-8").rstrip("=")
    digest = hashlib.sha256(code_verifier.encode("utf-8")).digest()
    code_challenge = base64.urlsafe_b64encode(
        digest).decode("utf-8").rstrip("=")
    return code_verifier, code_challenge


def _build_integration_credential_report() -> dict:
    service_requirements: dict[str, list[str]] = {
        "tiktok": [
            "tiktok_client_key",
            "tiktok_client_secret",
            "tiktok_redirect_uri",
            "tiktok_refresh_token",
            "tiktok_account_id",
        ],
        "tts_provider": ["tts_api_key"],
        "video_render_provider": ["video_render_api_key"],
        "storage_provider": ["storage_access_key", "storage_secret_key"],
        "affiliate_provider": ["affiliate_api_key", "affiliate_account_id"],
    }

    service_results = []
    missing_env_vars: set[str] = set()
    for service_name, fields in service_requirements.items():
        missing_fields = [
            field_name
            for field_name in fields
            if not _is_configured(getattr(settings, field_name, None))
        ]
        missing_env_vars.update(missing_fields)
        masked_values = {
            field_name: _mask_secret(getattr(settings, field_name, None))
            for field_name in fields
            if _is_configured(getattr(settings, field_name, None))
        }
        configured_fields = len(fields) - len(missing_fields)
        status = "ok" if not missing_fields else "missing_credentials"
        severity = _credential_severity(service_name, missing_fields)
        service_results.append(
            {
                "service": service_name,
                "status": status,
                "severity": severity,
                "required_fields": len(fields),
                "configured_fields": configured_fields,
                "missing_fields": missing_fields,
                "masked_values": masked_values,
            }
        )

    overall_status = "ok" if all(
        item["status"] == "ok" for item in service_results) else "missing_credentials"
    ordered_missing_env_vars = sorted(missing_env_vars)
    env_export_snippet = "\n".join(
        f"{name}=" for name in ordered_missing_env_vars)
    return {
        "overall_status": overall_status,
        "checked_at": datetime.now(timezone.utc),
        "services": service_results,
        "missing_env_vars": ordered_missing_env_vars,
        "env_export_snippet": env_export_snippet,
    }


@auth_router.get("/auth/tiktok/config-check", include_in_schema=False)
def tiktok_oauth_config_check() -> dict:
    client_key = settings.tiktok_client_key or ""
    client_secret = settings.tiktok_client_secret or ""
    redirect_uri = settings.tiktok_redirect_uri or ""

    parsed_redirect_uri = urlparse(
        redirect_uri.strip()) if _is_configured(redirect_uri) else None
    redirect_uri_has_valid_shape = bool(
        parsed_redirect_uri
        and parsed_redirect_uri.scheme in {"http", "https"}
        and parsed_redirect_uri.netloc
    )

    checks = [
        {
            "name": "tiktok_client_key_configured",
            "ok": _is_configured(client_key),
            "detail": "TIKTOK_CLIENT_KEY is set" if _is_configured(client_key) else "Missing TIKTOK_CLIENT_KEY",
        },
        {
            "name": "tiktok_client_secret_configured",
            "ok": _is_configured(client_secret),
            "detail": "TIKTOK_CLIENT_SECRET is set" if _is_configured(client_secret) else "Missing TIKTOK_CLIENT_SECRET",
        },
        {
            "name": "tiktok_redirect_uri_configured",
            "ok": _is_configured(redirect_uri),
            "detail": "TIKTOK_REDIRECT_URI is set" if _is_configured(redirect_uri) else "Missing TIKTOK_REDIRECT_URI",
        },
        {
            "name": "tiktok_redirect_uri_format",
            "ok": redirect_uri_has_valid_shape,
            "detail": "Redirect URI has valid http/https format" if redirect_uri_has_valid_shape else "Redirect URI must be a valid http/https URL",
        },
    ]

    ready_for_redirect = all(
        item["ok"]
        for item in checks
        if item["name"] in {"tiktok_client_key_configured", "tiktok_redirect_uri_configured", "tiktok_redirect_uri_format"}
    )
    ready_for_token_exchange = all(item["ok"] for item in checks)
    failed_checks = [item["name"] for item in checks if not item["ok"]]

    return {
        "overall_status": "ok" if ready_for_token_exchange else "fail",
        "ready_for_redirect": ready_for_redirect,
        "ready_for_token_exchange": ready_for_token_exchange,
        "failed_checks": failed_checks,
        "checks": checks,
        "masked": {
            "tiktok_client_key": _mask_secret(client_key),
            "tiktok_redirect_uri": redirect_uri,
        },
        "next_steps": [
            "Fix failed checks in .env and restart API",
            "Confirm TikTok app redirect URI matches TIKTOK_REDIRECT_URI exactly",
            "Open /auth/tiktok/login to start OAuth flow",
        ],
    }


@auth_router.get("/auth/tiktok/login", include_in_schema=False)
def tiktok_oauth_login(
    scopes: str = Query(default="user.info.basic,video.publish"),
    state: str | None = Query(default=None),
) -> RedirectResponse:
    missing_config = [
        name
        for name in ["tiktok_client_key", "tiktok_redirect_uri"]
        if not _is_configured(getattr(settings, name, None))
    ]
    if missing_config:
        raise HTTPException(
            status_code=503,
            detail=f"Missing TikTok OAuth config: {', '.join(missing_config)}",
        )

    oauth_state = state.strip() if state else str(uuid.uuid4())
    code_verifier, code_challenge = _generate_pkce_pair()
    authorize_query = urlencode(
        {
            "client_key": settings.tiktok_client_key,
            "response_type": "code",
            "scope": scopes,
            "redirect_uri": settings.tiktok_redirect_uri,
            "state": oauth_state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
    )
    authorize_url = f"https://www.tiktok.com/v2/auth/authorize/?{authorize_query}"
    response = RedirectResponse(url=authorize_url, status_code=302)
    response.set_cookie(
        key="tikforge_tiktok_pkce_verifier",
        value=code_verifier,
        httponly=True,
        samesite="lax",
        max_age=600,
        secure=False,
    )
    return response


@auth_router.get("/auth/tiktok/callback", response_class=HTMLResponse, include_in_schema=False)
def tiktok_oauth_callback(
    code: str | None = Query(default=None),
    error: str | None = Query(default=None),
    error_description: str | None = Query(default=None),
    pkce_verifier: str | None = Cookie(
        default=None, alias="tikforge_tiktok_pkce_verifier"),
) -> HTMLResponse:
    if error:
        message = error_description or "User denied access or provider returned an OAuth error"
        raise HTTPException(
            status_code=400, detail=f"TikTok OAuth error: {error} - {message}")
    if not code:
        raise HTTPException(
            status_code=400, detail="Missing OAuth authorization code")

    missing_config = [
        name
        for name in ["tiktok_client_key", "tiktok_client_secret", "tiktok_redirect_uri"]
        if not _is_configured(getattr(settings, name, None))
    ]
    if missing_config:
        raise HTTPException(
            status_code=503,
            detail=f"Missing TikTok OAuth config: {', '.join(missing_config)}",
        )
    if not _is_configured(pkce_verifier):
        raise HTTPException(
            status_code=400,
            detail="Missing PKCE verifier cookie. Restart OAuth from /auth/tiktok/login.",
        )

    payload = urlencode(
        {
            "client_key": settings.tiktok_client_key,
            "client_secret": settings.tiktok_client_secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": settings.tiktok_redirect_uri,
            "code_verifier": pkce_verifier,
        }
    ).encode("utf-8")
    request = Request(
        "https://open.tiktokapis.com/v2/oauth/token/",
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )

    try:
        with urlopen(request, timeout=20) as response:
            response_raw = response.read().decode("utf-8")
    except (URLError, TimeoutError, ValueError) as exc:
        raise HTTPException(
            status_code=502, detail=f"Failed to exchange TikTok authorization code: {exc}") from exc

    try:
        token_response = json.loads(response_raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=502, detail="TikTok token response is not valid JSON") from exc

    token_data = _extract_tiktok_token_payload(token_response)
    refresh_token = str(token_data.get("refresh_token") or "").strip()
    account_id = str(
        token_data.get("open_id")
        or token_data.get("creator_id")
        or token_data.get("union_id")
        or ""
    ).strip()
    if not refresh_token:
        raise HTTPException(
            status_code=502,
            detail="TikTok token response did not include refresh_token",
        )

    env_snippet = "\n".join(
        [
            f"TIKTOK_REFRESH_TOKEN={refresh_token}",
            f"TIKTOK_ACCOUNT_ID={account_id}",
        ]
    )
    html_content = f"""
    <!doctype html>
    <html>
    <head>
      <meta charset=\"utf-8\" />
      <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\" />
      <title>TikTok OAuth Callback</title>
      <style>
        body {{ font-family: Segoe UI, sans-serif; margin: 24px; background: #f8fafc; color: #0f172a; }}
        .panel {{ max-width: 860px; background: #fff; border: 1px solid #dbe3ee; border-radius: 12px; padding: 18px; }}
        h2 {{ margin-top: 0; }}
        textarea {{ width: 100%; min-height: 120px; font-family: Consolas, monospace; font-size: 13px; }}
        .ok {{ color: #0f766e; font-weight: 600; }}
      </style>
    </head>
    <body>
      <div class=\"panel\">
        <h2>TikTok OAuth Exchange Completed</h2>
        <p class=\"ok\">Authorization code was exchanged successfully.</p>
        <p>Copy these values into your .env file:</p>
        <textarea readonly>{html.escape(env_snippet)}</textarea>
        <p>Detected account identifier: <strong>{html.escape(account_id or '(not returned by provider)')}</strong></p>
      </div>
    </body>
    </html>
    """
    response = HTMLResponse(content=html_content)
    response.delete_cookie("tikforge_tiktok_pkce_verifier")
    return response


@router.get("", include_in_schema=False)
def api_root() -> dict:
    return {"message": "TikForge API"}


@router.get("/dashboard", response_model=DashboardSummaryResponse)
def dashboard_summary(
    window_hours: int | None = Query(default=None, ge=1, le=24 * 30),
    db: Session = Depends(get_db),
) -> DashboardSummaryResponse:
    cutoff = _build_cutoff(window_hours)

    total_jobs = _apply_dashboard_window(
        db.query(func.count(VideoJob.id)), cutoff).scalar() or 0
    queued_jobs = _apply_dashboard_window(db.query(func.count(VideoJob.id)), cutoff).filter(
        VideoJob.status == JobStatus.queued).scalar() or 0
    processing_jobs = _apply_dashboard_window(db.query(func.count(VideoJob.id)), cutoff).filter(
        VideoJob.status == JobStatus.processing).scalar() or 0
    completed_jobs = _apply_dashboard_window(db.query(func.count(VideoJob.id)), cutoff).filter(
        VideoJob.status == JobStatus.completed).scalar() or 0
    failed_jobs = _apply_dashboard_window(db.query(func.count(VideoJob.id)), cutoff).filter(
        VideoJob.status == JobStatus.failed).scalar() or 0

    duration_values = (
        _apply_dashboard_window(db.query(VideoJob.duration_ms), cutoff)
        .filter(VideoJob.status == JobStatus.completed, VideoJob.duration_ms.isnot(None))
        .all()
    )
    completed_durations = [value[0]
                           for value in duration_values if value and value[0] is not None]
    median_duration_ms = int(median(completed_durations)
                             ) if completed_durations else None

    fail_reason_rows = (
        _apply_dashboard_window(db.query(VideoJob.error_message, func.count(
            VideoJob.id).label("count")), cutoff)
        .filter(VideoJob.status == JobStatus.failed, VideoJob.error_message.isnot(None))
        .group_by(VideoJob.error_message)
        .order_by(func.count(VideoJob.id).desc())
        .limit(3)
        .all()
    )
    top_fail_reasons = [
        {"reason": str(reason), "count": int(count)} for reason, count in fail_reason_rows if reason
    ]

    retrying_jobs = _apply_dashboard_window(db.query(func.count(VideoJob.id)), cutoff).filter(
        VideoJob.status == JobStatus.processing,
        VideoJob.current_step == "pipeline_retrying",
    ).scalar() or 0

    failed_after_retries_jobs = _apply_dashboard_window(db.query(func.count(VideoJob.id)), cutoff).filter(
        VideoJob.status == JobStatus.failed,
        VideoJob.error_message.like("Failed after % retries:%"),
    ).scalar() or 0

    completed_payloads = _apply_dashboard_window(db.query(VideoJob.result_payload), cutoff).filter(
        VideoJob.status == JobStatus.completed,
        VideoJob.result_payload.isnot(None),
    ).all()
    completed_with_retry_jobs = sum(
        1
        for (payload,) in completed_payloads
        if isinstance(payload, dict) and int(payload.get("retry_attempts", 0) or 0) > 0
    )

    retry_attempted_jobs = retrying_jobs + \
        failed_after_retries_jobs + completed_with_retry_jobs
    retry_rate = round(retry_attempted_jobs / total_jobs,
                       4) if total_jobs > 0 else None

    top_niches = _get_top_niche_stats(
        db,
        status=None,
        window_hours=window_hours,
        current_step=None,
        niche=None,
    )

    return DashboardSummaryResponse(
        window_hours=window_hours,
        total_jobs=total_jobs,
        queued_jobs=queued_jobs,
        processing_jobs=processing_jobs,
        completed_jobs=completed_jobs,
        failed_jobs=failed_jobs,
        median_duration_ms=median_duration_ms,
        top_fail_reasons=top_fail_reasons,
        retrying_jobs=retrying_jobs,
        completed_with_retry_jobs=completed_with_retry_jobs,
        failed_after_retries_jobs=failed_after_retries_jobs,
        retry_attempted_jobs=retry_attempted_jobs,
        retry_rate=retry_rate,
        top_niches=top_niches,
    )


@router.get("/health")
def health_check() -> dict:
    return {"status": "ok"}


@router.get("/integrations/credentials/check", response_model=IntegrationCredentialCheckResponse)
def integrations_credentials_check() -> IntegrationCredentialCheckResponse:
    return IntegrationCredentialCheckResponse(**_build_integration_credential_report())


@router.post("/video-jobs", response_model=VideoJobResponse)
def enqueue_video_job(payload: VideoJobRequest, db: Session = Depends(get_db)) -> VideoJobResponse:
    job_id = str(uuid.uuid4())

    job = VideoJob(
        id=job_id,
        task_id=job_id,
        product_link=str(payload.product_link),
        niche=payload.niche,
        status=JobStatus.queued,
    )
    db.add(job)
    db.commit()

    generate_video.apply_async(
        kwargs={
            "job_id": job_id,
            "product_link": str(payload.product_link),
            "niche": payload.niche,
        },
        task_id=job_id,
    )

    return VideoJobResponse(job_id=job_id, task_id=job_id, status=JobStatus.queued.value)


@router.post("/video-jobs/batch", response_model=BatchVideoJobResponse)
def enqueue_batch_video_jobs(payload: BatchVideoJobRequest, db: Session = Depends(get_db)) -> BatchVideoJobResponse:
    try:
        with urlopen(str(payload.csv_url), timeout=15) as response:
            raw_csv = response.read()
    except (URLError, TimeoutError, ValueError) as exc:
        raise HTTPException(
            status_code=400, detail=f"Unable to fetch CSV: {exc}") from exc

    csv_text = raw_csv.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(csv_text))
    if not reader.fieldnames or "product_link" not in [field.strip() for field in reader.fieldnames if field]:
        raise HTTPException(
            status_code=400, detail="CSV must include 'product_link' column")

    rows = list(reader)
    if not rows:
        raise HTTPException(status_code=400, detail="CSV has no data rows")
    if len(rows) > MAX_BATCH_ROWS:
        raise HTTPException(
            status_code=400,
            detail=f"CSV row count exceeds limit {MAX_BATCH_ROWS}",
        )

    accepted = []
    rejected = []
    created_count = 0
    reused_count = 0

    for index, row in enumerate(rows, start=2):
        product_link_raw = (row.get("product_link") or "").strip()
        niche_raw = (row.get("niche") or "").strip()
        resolved_niche = niche_raw or (payload.default_niche or "").strip()

        if not product_link_raw:
            rejected.append(
                {
                    "line_number": index,
                    "error": "Missing product_link",
                    "product_link": None,
                }
            )
            continue

        try:
            validated_link = str(
                _http_url_adapter.validate_python(product_link_raw))
        except ValidationError:
            rejected.append(
                {
                    "line_number": index,
                    "error": "Invalid product_link URL",
                    "product_link": product_link_raw,
                }
            )
            continue

        if not resolved_niche:
            rejected.append(
                {
                    "line_number": index,
                    "error": "Missing niche and default_niche",
                    "product_link": product_link_raw,
                }
            )
            continue

        task_id = _build_batch_task_id(
            csv_url=str(payload.csv_url),
            idempotency_key=payload.idempotency_key,
            line_number=index,
            product_link=validated_link,
            niche=resolved_niche,
        )
        existing_job = _find_job_by_task_id(db, task_id)
        if existing_job:
            reused_count += 1
            accepted.append(
                {
                    "line_number": index,
                    "job_id": existing_job.id,
                    "task_id": existing_job.task_id,
                    "status": existing_job.status.value,
                    "reused": True,
                }
            )
            continue

        job_id = str(uuid.uuid4())
        job = VideoJob(
            id=job_id,
            task_id=task_id,
            product_link=validated_link,
            niche=resolved_niche,
            status=JobStatus.queued,
        )
        db.add(job)
        db.commit()
        created_count += 1

        generate_video.apply_async(
            kwargs={
                "job_id": job_id,
                "product_link": validated_link,
                "niche": resolved_niche,
            },
            task_id=task_id,
        )

        accepted.append(
            {
                "line_number": index,
                "job_id": job_id,
                "task_id": task_id,
                "status": JobStatus.queued.value,
                "reused": False,
            }
        )

    return BatchVideoJobResponse(
        accepted_count=len(accepted),
        rejected_count=len(rejected),
        created_count=created_count,
        reused_count=reused_count,
        jobs=accepted,
        rejected=rejected,
    )


@router.get("/video-jobs/{task_id}", response_model=VideoJobStatusResponse)
def get_video_job_status(task_id: str, db: Session = Depends(get_db)) -> VideoJobStatusResponse:
    job = db.query(VideoJob).filter(VideoJob.task_id == task_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    return VideoJobStatusResponse(
        job_id=job.id,
        task_id=job.task_id,
        status=job.status.value,
        current_step=job.current_step,
        started_at=job.started_at,
        finished_at=job.finished_at,
        duration_ms=job.duration_ms,
        provider_cost_estimate=job.provider_cost_estimate,
        result=job.result_payload,
        error=job.error_message,
    )


@router.get("/video-jobs", response_model=list[VideoJobStatusResponse])
def list_video_jobs(
    status: JobStatus | None = Query(default=None),
    window_hours: int | None = Query(default=None, ge=1, le=24 * 30),
    current_step: str | None = Query(default=None),
    niche: str | None = Query(default=None),
    sort_by: str = Query(default="created_at",
                         pattern="^(created_at|duration_ms|status)$"),
    sort_order: str = Query(default="desc", pattern="^(asc|desc)$"),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[VideoJobStatusResponse]:
    jobs = _apply_jobs_sort(
        _build_jobs_query(
            db,
            status=status,
            window_hours=window_hours,
            current_step=current_step,
            niche=niche,
        ),
        sort_by=sort_by,
        sort_order=sort_order,
    ).limit(limit).all()
    return [
        VideoJobStatusResponse(
            job_id=job.id,
            task_id=job.task_id,
            status=job.status.value,
            current_step=job.current_step,
            started_at=job.started_at,
            finished_at=job.finished_at,
            duration_ms=job.duration_ms,
            provider_cost_estimate=job.provider_cost_estimate,
            result=job.result_payload,
            error=job.error_message,
        )
        for job in jobs
    ]


@router.get("/dashboard/view", response_class=HTMLResponse, include_in_schema=False)
def dashboard_view(
    status: JobStatus | None = Query(default=None),
    window_hours: int | None = Query(default=None, ge=1, le=24 * 30),
    current_step: str | None = Query(default=None),
    niche: str | None = Query(default=None),
    sort_by: str = Query(default="created_at",
                         pattern="^(created_at|duration_ms|status)$"),
    sort_order: str = Query(default="desc", pattern="^(asc|desc)$"),
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    jobs = _apply_jobs_sort(
        _build_jobs_query(
            db,
            status=status,
            window_hours=window_hours,
            current_step=current_step,
            niche=niche,
        ),
        sort_by=sort_by,
        sort_order=sort_order,
    ).limit(limit).all()
    summary = {
        "total": db.query(func.count(VideoJob.id)).scalar() or 0,
        "queued": db.query(func.count(VideoJob.id)).filter(VideoJob.status == JobStatus.queued).scalar() or 0,
        "processing": db.query(func.count(VideoJob.id)).filter(VideoJob.status == JobStatus.processing).scalar() or 0,
        "completed": db.query(func.count(VideoJob.id)).filter(VideoJob.status == JobStatus.completed).scalar() or 0,
        "failed": db.query(func.count(VideoJob.id)).filter(VideoJob.status == JobStatus.failed).scalar() or 0,
    }
    selected_status = status.value if status is not None else ""
    selected_window = str(window_hours) if window_hours is not None else ""
    selected_current_step = current_step or ""
    selected_niche = niche or ""
    selected_sort_by = sort_by
    selected_sort_order = sort_order
    top_niches = _get_top_niche_stats(
        db,
        status=status,
        window_hours=window_hours,
        current_step=current_step,
        niche=niche,
    )
    total_jobs = summary["total"]
    active_jobs = summary["queued"] + summary["processing"]
    active_rate = round((active_jobs / total_jobs) * 100,
                        1) if total_jobs else 0.0
    failure_rate = round((summary["failed"] / total_jobs) *
                         100, 1) if total_jobs else 0.0
    app_env = html.escape(settings.app_env)
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    sample_enqueue_cmd = html.escape(
        "curl -X POST http://localhost:8000/api/video-jobs -H \"Content-Type: application/json\" -d '{\"product_link\":\"https://example.com/p/1\",\"niche\":\"beauty\"}'"
    )
    integration_report = _build_integration_credential_report()
    integration_checked_at = integration_report["checked_at"].strftime(
        "%Y-%m-%d %H:%M:%S UTC")
    missing_env_snippet = html.escape(integration_report["env_export_snippet"])

    rows = "".join(
        (
            f"<tr><td>{html.escape(job.id)}</td><td>{html.escape(job.niche)}</td><td>{html.escape(job.status.value)}</td>"
            f"<td>{html.escape(job.current_step or '')}</td><td>{job.duration_ms or ''}</td><td>{job.created_at}</td><td>{html.escape(job.error_message or '')}</td></tr>"
        )
        for job in jobs
    )
    niche_rows = "".join(
        (
            f"<tr><td>{item['niche']}</td><td>{item['total_jobs']}</td><td>{item['completed_jobs']}</td><td>{item['failed_jobs']}</td></tr>"
        )
        for item in top_niches
    )
    if niche_rows:
        niche_table_html = (
            f"<table><thead><tr><th>Niche</th><th>Total</th><th>Completed</th><th>Failed</th></tr></thead><tbody>{niche_rows}</tbody></table>"
        )
    else:
        niche_table_html = '<div class="empty">No niche data for current filters.</div>'
    integration_rows = "".join(
        (
            f"<tr><td>{html.escape(item['service'])}</td>"
            f"<td class=\"{'status-ok' if item['status'] == 'ok' else 'status-warn'}\">{html.escape(item['status'])}</td>"
            f"<td>{html.escape(item['severity'])}</td>"
            f"<td>{item['configured_fields']}/{item['required_fields']}</td>"
            f"<td>{html.escape(', '.join(item['missing_fields']) if item['missing_fields'] else '-')}</td>"
            f"<td>{html.escape(_format_masked_values(item['masked_values']))}</td></tr>"
        )
        for item in integration_report["services"]
    )

    html_content = f"""
    <!doctype html>
    <html>
    <head>
      <meta charset=\"utf-8\" />
      <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\" />
      <title>TikForge Dashboard</title>
      <style>
        :root {{
          --bg: #f1f5f9;
          --surface: #ffffff;
          --ink: #0f172a;
          --muted: #64748b;
          --accent: #0f766e;
          --accent-soft: #ccfbf1;
          --border: #dbe3ee;
          --critical: #b91c1c;
        }}
        body {{ font-family: Segoe UI, sans-serif; margin: 20px; background: radial-gradient(circle at top right, #dcfce7 0%, var(--bg) 45%); color: var(--ink); }}
        h2 {{ margin-bottom: 6px; }}
        .subline {{ margin: 0 0 16px 0; color: var(--muted); font-size: 13px; }}
        .cards {{ display: grid; grid-template-columns: repeat(auto-fit,minmax(140px,1fr)); gap: 12px; margin-bottom: 20px; }}
        .card {{ background: var(--surface); border-radius: 12px; padding: 14px; border: 1px solid var(--border); box-shadow: 0 1px 2px rgba(2,6,23,0.05); }}
        .filters {{ display: flex; gap: 12px; flex-wrap: wrap; align-items: end; margin-bottom: 20px; background: var(--surface); padding: 14px; border: 1px solid var(--border); border-radius: 12px; }}
        .filters label {{ display: flex; flex-direction: column; gap: 6px; font-size: 12px; color: var(--muted); }}
        .filters select, .filters input {{ min-width: 140px; padding: 8px 10px; border: 1px solid #cbd5e1; border-radius: 8px; font: inherit; color: var(--ink); background: #f8fafc; }}
        .filters button {{ padding: 9px 14px; border-radius: 8px; border: 0; background: var(--accent); color: #fff; font: inherit; cursor: pointer; }}
        .label {{ font-size: 12px; color: var(--muted); }}
        .value {{ font-size: 24px; font-weight: 700; margin-top: 4px; }}
        .grid-two {{ display: grid; grid-template-columns: minmax(0, 2fr) minmax(300px, 1fr); gap: 16px; align-items: start; margin-bottom: 16px; }}
        .grid-three {{ display: grid; grid-template-columns: repeat(auto-fit,minmax(280px,1fr)); gap: 16px; align-items: start; }}
        table {{ width: 100%; border-collapse: collapse; background: var(--surface); border-radius: 10px; overflow: hidden; }}
        th, td {{ padding: 10px; border-bottom: 1px solid var(--border); text-align: left; font-size: 13px; vertical-align: top; }}
        th {{ background: #0f172a; color: #fff; }}
        .panel {{ background: var(--surface); border-radius: 12px; border: 1px solid var(--border); overflow: hidden; box-shadow: 0 1px 2px rgba(2,6,23,0.05); }}
        .panel h3 {{ margin: 0; padding: 14px; font-size: 15px; border-bottom: 1px solid var(--border); background: #f8fafc; }}
        .panel-body {{ padding: 14px; }}
        .empty {{ padding: 14px; color: var(--muted); font-size: 13px; }}
        .status-ok {{ color: var(--accent); font-weight: 600; }}
        .status-warn {{ color: var(--critical); font-weight: 600; }}
        .list {{ margin: 0; padding-left: 18px; color: #1e293b; font-size: 13px; }}
        .cmd {{ margin: 0 0 10px 0; padding: 10px; border-radius: 8px; background: #0f172a; color: #e2e8f0; font-family: Consolas, monospace; font-size: 12px; white-space: pre-wrap; }}
        .quick-links a {{ display: inline-block; margin: 0 8px 8px 0; padding: 6px 10px; background: var(--accent-soft); border: 1px solid #99f6e4; border-radius: 999px; color: #115e59; text-decoration: none; font-size: 12px; }}
                .btn-connect {{ display: inline-block; margin: 10px 8px 0 0; padding: 8px 12px; border-radius: 8px; background: #0f766e; color: #fff; text-decoration: none; font-size: 13px; font-weight: 600; }}
                .hint {{ margin-top: 10px; color: var(--muted); font-size: 12px; line-height: 1.4; }}
      </style>
    </head>
    <body>
      <h2>TikForge Control & Deployment View</h2>
      <p class="subline">Environment: <strong>{app_env}</strong> | Generated at: {generated_at}</p>
      <form class="filters" method="get" action="/api/dashboard/view">
          <label>Status
              <select name="status">
                  <option value="" {'selected' if selected_status == '' else ''}>All</option>
                  <option value="queued" {'selected' if selected_status == 'queued' else ''}>Queued</option>
                  <option value="processing" {'selected' if selected_status == 'processing' else ''}>Processing</option>
                  <option value="completed" {'selected' if selected_status == 'completed' else ''}>Completed</option>
                  <option value="failed" {'selected' if selected_status == 'failed' else ''}>Failed</option>
              </select>
          </label>
          <label>Window Hours
              <input type="number" name="window_hours" min="1" max="720" value="{selected_window}" placeholder="24" />
          </label>
          <label>Current Step
              <input type="text" name="current_step" value="{selected_current_step}" placeholder="pipeline_retrying" />
          </label>
          <label>Niche
              <input type="text" name="niche" value="{selected_niche}" placeholder="beauty" />
          </label>
          <label>Sort By
              <select name="sort_by">
                  <option value="created_at" {'selected' if selected_sort_by == 'created_at' else ''}>Created At</option>
                  <option value="duration_ms" {'selected' if selected_sort_by == 'duration_ms' else ''}>Duration</option>
                  <option value="status" {'selected' if selected_sort_by == 'status' else ''}>Status</option>
              </select>
          </label>
          <label>Sort Order
              <select name="sort_order">
                  <option value="desc" {'selected' if selected_sort_order == 'desc' else ''}>Descending</option>
                  <option value="asc" {'selected' if selected_sort_order == 'asc' else ''}>Ascending</option>
              </select>
          </label>
          <label>Limit
              <input type="number" name="limit" min="1" max="100" value="{limit}" />
          </label>
          <button type="submit">Apply</button>
      </form>
      <div class=\"cards\">
          <div class=\"card\"><div class=\"label\">Total</div><div class=\"value\">{summary['total']}</div></div>
          <div class=\"card\"><div class=\"label\">Queued</div><div class=\"value\">{summary['queued']}</div></div>
          <div class=\"card\"><div class=\"label\">Processing</div><div class=\"value\">{summary['processing']}</div></div>
          <div class=\"card\"><div class=\"label\">Completed</div><div class=\"value\">{summary['completed']}</div></div>
          <div class=\"card\"><div class=\"label\">Failed</div><div class=\"value\">{summary['failed']}</div></div>
          <div class=\"card\"><div class=\"label\">Active Rate</div><div class=\"value\">{active_rate}%</div></div>
          <div class=\"card\"><div class=\"label\">Failure Rate</div><div class=\"value\">{failure_rate}%</div></div>
      </div>
      <div class=\"grid-two\">
          <div class=\"panel\">
              <h3>Jobs</h3>
              <table>
                  <thead><tr><th>Job ID</th><th>Niche</th><th>Status</th><th>Current Step</th><th>Duration ms</th><th>Created At</th><th>Error</th></tr></thead>
                  <tbody>{rows}</tbody>
              </table>
          </div>
          <div class=\"panel\">
              <h3>Top Niches</h3>
              {niche_table_html}
          </div>
      </div>
      <div class=\"grid-three\">
          <div class=\"panel\">
              <h3>Control Center</h3>
              <div class=\"panel-body\">
                  <p>API Health: <span class=\"status-ok\">/api/health</span></p>
                  <p>Worker Monitor: <span class=\"status-ok\">Flower :5555</span></p>
                  <p>Current Queue Pressure: <span class=\"{'status-warn' if active_jobs > 0 else 'status-ok'}\">{active_jobs} active jobs</span></p>
                  <div class=\"quick-links\">
                    <a href=\"/api/health\">Health</a>
                    <a href=\"/api/dashboard\">Dashboard JSON</a>
                    <a href=\"/api/video-jobs\">Recent Jobs</a>
                                        <a href="/api/integrations/credentials/check">Credential Check</a>
                                        <a href="/auth/tiktok/login">Connect TikTok</a>
                    <a href=\"/docs\">OpenAPI Docs</a>
                  </div>
              </div>
          </div>
          <div class=\"panel\">
              <h3>Credential Checks</h3>
              <div class=\"panel-body\">
                  <p>Overall Status: <span id=\"cred-overall-status\" class=\"{'status-ok' if integration_report['overall_status'] == 'ok' else 'status-warn'}\">{integration_report['overall_status']}</span></p>
                  <p>Checked At: <span id=\"cred-checked-at\">{integration_checked_at}</span></p>
                                    <a class="btn-connect" href="/auth/tiktok/login">Connect TikTok OAuth</a>
                  <button type=\"button\" id=\"refresh-credentials\">Refresh Credential Check</button>
                  <table>
                      <thead><tr><th>Service</th><th>Status</th><th>Severity</th><th>Configured</th><th>Missing Fields</th><th>Masked Values</th></tr></thead>
                      <tbody id=\"credentials-body\">{integration_rows}</tbody>
                  </table>
                                    <p class="hint">If TikTok shows error <strong>client_key</strong>, re-check <strong>TIKTOK_CLIENT_KEY</strong> in .env, app status on TikTok Developer (active/live), and ensure the key belongs to the same app as the configured redirect URI.</p>
                  <p style=\"margin-top:12px\">Missing Env Checklist (copy-ready):</p>
                  <textarea id=\"missing-env-snippet\" readonly style=\"width:100%;min-height:90px\">{missing_env_snippet}</textarea>
                  <p style=\"margin-top:8px\">
                    <button type=\"button\" id=\"copy-missing-env\">Copy Checklist</button>
                    <span id=\"copy-missing-env-status\" class=\"label\"></span>
                  </p>
              </div>
          </div>
          <div class=\"panel\">
              <h3>Deployment Runbook</h3>
              <div class=\"panel-body\">
                  <ol class=\"list\">
                      <li>Prepare environment variables in root .env.</li>
                      <li>Build and start API, worker, Redis, Postgres, Flower.</li>
                      <li>Validate health, enqueue a sample job, monitor task state.</li>
                  </ol>
                  <p class=\"cmd\">docker compose up --build</p>
                  <p class=\"cmd\">curl http://localhost:8000/api/health</p>
                  <p class=\"cmd\">{sample_enqueue_cmd}</p>
              </div>
          </div>
          <div class=\"panel\">
              <h3>Operational Notes</h3>
              <div class=\"panel-body\">
                  <ul class=\"list\">
                      <li>Expected lifecycle: queued -> processing -> completed|failed.</li>
                      <li>Use window and status filters to isolate problematic periods.</li>
                      <li>Review failed jobs and top niches before scaling worker concurrency.</li>
                      <li>Use /api/dashboard for machine-readable telemetry integration.</li>
                  </ul>
              </div>
          </div>
      </div>
            <script>
                const refreshButton = document.getElementById("refresh-credentials");
                const credentialsBody = document.getElementById("credentials-body");
                const overallStatusEl = document.getElementById("cred-overall-status");
                const checkedAtEl = document.getElementById("cred-checked-at");
                const missingEnvSnippetEl = document.getElementById("missing-env-snippet");
                const copyMissingEnvButton = document.getElementById("copy-missing-env");
                const copyMissingEnvStatus = document.getElementById("copy-missing-env-status");
                let copyStatusTimer = null;

                function esc(value) {{
                    return String(value)
                        .replaceAll("&", "&amp;")
                        .replaceAll("<", "&lt;")
                        .replaceAll(">", "&gt;")
                        .replaceAll('"', "&quot;")
                        .replaceAll("'", "&#39;");
                }}

                async function refreshCredentialCheck() {{
                    try {{
                        refreshButton.disabled = true;
                        refreshButton.textContent = "Refreshing...";

                        const response = await fetch("/api/integrations/credentials/check", {{
                            cache: "no-store"
                        }});
                        if (!response.ok) {{
                            throw new Error("Credential check request failed");
                        }}

                        const payload = await response.json();
                        overallStatusEl.textContent = payload.overall_status;
                        overallStatusEl.className = payload.overall_status === "ok" ? "status-ok" : "status-warn";

                        const checkedAt = new Date(payload.checked_at);
                        checkedAtEl.textContent = Number.isNaN(checkedAt.getTime())
                            ? payload.checked_at
                            : checkedAt.toISOString().replace("T", " ").replace(".000Z", " UTC");

                        const rows = payload.services.map((service) => {{
                            const missing = service.missing_fields.length > 0 ? service.missing_fields.join(", ") : "-";
                            const maskedEntries = Object.entries(service.masked_values || {{}});
                            const masked = maskedEntries.length > 0
                                ? maskedEntries.map((entry) => entry[0] + "=" + entry[1]).join(", ")
                                : "-";
                            const statusClass = service.status === "ok" ? "status-ok" : "status-warn";
                            return "<tr>"
                                + "<td>" + esc(service.service) + "</td>"
                                + "<td class=\"" + statusClass + "\">" + esc(service.status) + "</td>"
                                + "<td>" + esc(service.severity) + "</td>"
                                + "<td>" + service.configured_fields + "/" + service.required_fields + "</td>"
                                + "<td>" + esc(missing) + "</td>"
                                + "<td>" + esc(masked) + "</td>"
                                + "</tr>";
                        }}).join("");

                        credentialsBody.innerHTML = rows;
                        missingEnvSnippetEl.value = payload.env_export_snippet || "";
                    }} catch (_err) {{
                        overallStatusEl.textContent = "check_failed";
                        overallStatusEl.className = "status-warn";
                    }} finally {{
                        refreshButton.disabled = false;
                        refreshButton.textContent = "Refresh Credential Check";
                    }}
                }}

                refreshButton.addEventListener("click", refreshCredentialCheck);

                async function copyMissingEnvChecklist() {{
                    try {{
                        if (copyStatusTimer) {{
                            clearTimeout(copyStatusTimer);
                            copyStatusTimer = null;
                        }}
                        await navigator.clipboard.writeText(missingEnvSnippetEl.value || "");
                        copyMissingEnvButton.textContent = "Copied!";
                        copyMissingEnvButton.disabled = true;
                        copyMissingEnvStatus.textContent = "Copied";
                        copyMissingEnvStatus.className = "status-ok";
                        setTimeout(() => {{
                            copyMissingEnvButton.textContent = "Copy Checklist";
                            copyMissingEnvButton.disabled = false;
                        }}, 2000);
                        copyStatusTimer = setTimeout(() => {{
                            copyMissingEnvStatus.textContent = "";
                            copyMissingEnvStatus.className = "label";
                            copyStatusTimer = null;
                        }}, 3000);
                    }} catch (_err) {{
                        if (copyStatusTimer) {{
                            clearTimeout(copyStatusTimer);
                            copyStatusTimer = null;
                        }}
                        copyMissingEnvButton.textContent = "Copy failed";
                        setTimeout(() => {{
                            copyMissingEnvButton.textContent = "Copy Checklist";
                        }}, 2000);
                        copyMissingEnvStatus.textContent = "Copy failed";
                        copyMissingEnvStatus.className = "status-warn";
                        copyStatusTimer = setTimeout(() => {{
                            copyMissingEnvStatus.textContent = "";
                            copyMissingEnvStatus.className = "label";
                            copyStatusTimer = null;
                        }}, 3000);
                    }}
                }}

                copyMissingEnvButton.addEventListener("click", copyMissingEnvChecklist);
            </script>
    </body>
    </html>
    """
    return HTMLResponse(content=html_content)
