from types import SimpleNamespace
from io import BytesIO
from unittest.mock import MagicMock, patch
import json

from fastapi.testclient import TestClient

from app.db.session import get_db
from app.main import app
from app.models.video_job import JobStatus
from app.api import routes


client = TestClient(app)


def _override_db(db):
    def _dep():
        yield db

    return _dep


def test_health_check_ok():
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


class _QueryChain:
    def __init__(self, scalar_values=None, all_values=None):
        self.scalar_values = list(scalar_values or [])
        self.all_values = list(all_values or [])

    def filter(self, *_args, **_kwargs):
        return self

    def group_by(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def scalar(self):
        return self.scalar_values.pop(0)

    def all(self):
        return self.all_values.pop(0)


def test_dashboard_summary_includes_median_and_top_fail_reasons():
    fake_db = MagicMock()
    fake_db.query.side_effect = [
        _QueryChain(scalar_values=[10]),
        _QueryChain(scalar_values=[2]),
        _QueryChain(scalar_values=[1]),
        _QueryChain(scalar_values=[6]),
        _QueryChain(scalar_values=[1]),
        _QueryChain(all_values=[[(1000,), (2000,), (3000,)]]),
        _QueryChain(all_values=[[('timeout from provider', 1)]]),
        _QueryChain(scalar_values=[1]),
        _QueryChain(scalar_values=[1]),
        _QueryChain(all_values=[[
            ({"retry_attempts": 0},),
            ({"retry_attempts": 2},),
            ({"retry_attempts": 1},),
        ]]),
        _QueryChain(all_values=[[
            ("beauty", 5, 3, 1),
            ("gadgets", 3, 1, 2),
        ]]),
    ]
    app.dependency_overrides[get_db] = _override_db(fake_db)

    response = client.get("/api/dashboard?window_hours=24")

    app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["window_hours"] == 24
    assert body["total_jobs"] == 10
    assert body["completed_jobs"] == 6
    assert body["median_duration_ms"] == 2000
    assert body["top_fail_reasons"] == [
        {"reason": "timeout from provider", "count": 1}]
    assert body["retrying_jobs"] == 1
    assert body["failed_after_retries_jobs"] == 1
    assert body["completed_with_retry_jobs"] == 2
    assert body["retry_attempted_jobs"] == 4
    assert body["retry_rate"] == 0.4
    assert body["top_niches"] == [
        {"niche": "beauty", "total_jobs": 5, "completed_jobs": 3, "failed_jobs": 1},
        {"niche": "gadgets", "total_jobs": 3,
            "completed_jobs": 1, "failed_jobs": 2},
    ]


def test_dashboard_summary_rejects_invalid_window_hours():
    response = client.get("/api/dashboard?window_hours=0")
    assert response.status_code == 422


def test_integrations_credentials_check_reports_missing_and_configured_fields(monkeypatch):
    monkeypatch.setattr(
        routes.settings, "tiktok_client_key", "", raising=False)
    monkeypatch.setattr(routes.settings, "tiktok_client_secret",
                        "", raising=False)
    monkeypatch.setattr(
        routes.settings, "tiktok_redirect_uri", "", raising=False)
    monkeypatch.setattr(
        routes.settings, "tiktok_refresh_token", "", raising=False)
    monkeypatch.setattr(
        routes.settings, "tiktok_account_id", "", raising=False)

    monkeypatch.setattr(routes.settings, "tts_api_key",
                        "tts-key", raising=False)
    monkeypatch.setattr(
        routes.settings, "video_render_api_key", "", raising=False)
    monkeypatch.setattr(routes.settings, "storage_access_key",
                        "storage-ak", raising=False)
    monkeypatch.setattr(
        routes.settings, "storage_secret_key", "", raising=False)
    monkeypatch.setattr(
        routes.settings, "affiliate_api_key", "", raising=False)
    monkeypatch.setattr(
        routes.settings, "affiliate_account_id", "", raising=False)

    response = client.get("/api/integrations/credentials/check")

    assert response.status_code == 200
    body = response.json()
    assert body["overall_status"] == "missing_credentials"
    assert "TIKTOK_CLIENT_KEY" not in body["env_export_snippet"]
    assert "tiktok_client_key=" in body["env_export_snippet"]
    assert "tiktok_client_key" in body["missing_env_vars"]
    services = {item["service"]: item for item in body["services"]}

    assert services["tiktok"]["status"] == "missing_credentials"
    assert services["tiktok"]["severity"] == "critical"
    assert "tiktok_client_key" in services["tiktok"]["missing_fields"]

    assert services["tts_provider"]["status"] == "ok"
    assert services["tts_provider"]["severity"] == "ok"
    assert services["tts_provider"]["configured_fields"] == 1
    assert services["tts_provider"]["masked_values"]["tts_api_key"]

    assert services["storage_provider"]["status"] == "missing_credentials"
    assert services["storage_provider"]["severity"] == "critical"
    assert services["storage_provider"]["configured_fields"] == 1
    assert services["storage_provider"]["masked_values"]["storage_access_key"]


def test_tiktok_oauth_callback_exchanges_code_to_refresh_token(monkeypatch):
    monkeypatch.setattr(routes.settings, "tiktok_client_key",
                        "client-key", raising=False)
    monkeypatch.setattr(routes.settings, "tiktok_client_secret",
                        "client-secret", raising=False)
    monkeypatch.setattr(
        routes.settings,
        "tiktok_redirect_uri",
        "http://localhost:8000/auth/tiktok/callback",
        raising=False,
    )

    token_payload = {
        "data": {
            "refresh_token": "refresh-xyz",
            "open_id": "account-123",
        }
    }
    with patch(
        "app.api.routes.urlopen",
        return_value=BytesIO(json.dumps(token_payload).encode("utf-8")),
    ) as mocked_urlopen:
        client.cookies.set("tikforge_tiktok_pkce_verifier",
                           "pkce-verifier-123")
        response = client.get(
            "/auth/tiktok/callback?code=auth-code-123",
        )
        client.cookies.clear()

    assert response.status_code == 200
    assert "TIKTOK_REFRESH_TOKEN=refresh-xyz" in response.text
    assert "TIKTOK_ACCOUNT_ID=account-123" in response.text
    request = mocked_urlopen.call_args.args[0]
    assert b"code_verifier=pkce-verifier-123" in request.data


def test_tiktok_oauth_callback_requires_authorization_code():
    response = client.get("/auth/tiktok/callback")
    assert response.status_code == 400
    assert response.json()["detail"] == "Missing OAuth authorization code"


def test_tiktok_oauth_callback_requires_pkce_cookie(monkeypatch):
    monkeypatch.setattr(routes.settings, "tiktok_client_key",
                        "client-key", raising=False)
    monkeypatch.setattr(routes.settings, "tiktok_client_secret",
                        "client-secret", raising=False)
    monkeypatch.setattr(
        routes.settings,
        "tiktok_redirect_uri",
        "http://localhost:8000/auth/tiktok/callback",
        raising=False,
    )

    response = client.get("/auth/tiktok/callback?code=auth-code-123")
    assert response.status_code == 400
    assert "Missing PKCE verifier cookie" in response.json()["detail"]


def test_tiktok_oauth_login_redirects_to_tiktok_authorize(monkeypatch):
    monkeypatch.setattr(routes.settings, "tiktok_client_key",
                        "client-key", raising=False)
    monkeypatch.setattr(
        routes.settings,
        "tiktok_redirect_uri",
        "http://localhost:8000/auth/tiktok/callback",
        raising=False,
    )

    response = client.get(
        "/auth/tiktok/login?state=state-abc&scopes=user.info.basic,video.publish",
        follow_redirects=False,
    )

    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith("https://www.tiktok.com/v2/auth/authorize/?")
    assert "client_key=client-key" in location
    assert "response_type=code" in location
    assert "redirect_uri=http%3A%2F%2Flocalhost%3A8000%2Fauth%2Ftiktok%2Fcallback" in location
    assert "scope=user.info.basic%2Cvideo.publish" in location
    assert "state=state-abc" in location
    assert "code_challenge=" in location
    assert "code_challenge_method=S256" in location
    assert response.cookies.get("tikforge_tiktok_pkce_verifier")


def test_tiktok_oauth_login_requires_config(monkeypatch):
    monkeypatch.setattr(routes.settings, "tiktok_client_key",
                        "", raising=False)
    monkeypatch.setattr(routes.settings, "tiktok_redirect_uri",
                        "", raising=False)

    response = client.get("/auth/tiktok/login", follow_redirects=False)

    assert response.status_code == 503
    assert "Missing TikTok OAuth config" in response.json()["detail"]


def test_tiktok_oauth_config_check_reports_failures(monkeypatch):
    monkeypatch.setattr(routes.settings, "tiktok_client_key",
                        "", raising=False)
    monkeypatch.setattr(routes.settings, "tiktok_client_secret",
                        "", raising=False)
    monkeypatch.setattr(routes.settings, "tiktok_redirect_uri",
                        "", raising=False)

    response = client.get("/auth/tiktok/config-check")

    assert response.status_code == 200
    payload = response.json()
    assert payload["overall_status"] == "fail"
    assert payload["ready_for_redirect"] is False
    assert payload["ready_for_token_exchange"] is False
    assert "tiktok_client_key_configured" in payload["failed_checks"]
    assert "tiktok_client_secret_configured" in payload["failed_checks"]


def test_tiktok_oauth_config_check_reports_ready(monkeypatch):
    monkeypatch.setattr(routes.settings, "tiktok_client_key",
                        "client-key", raising=False)
    monkeypatch.setattr(routes.settings, "tiktok_client_secret",
                        "client-secret", raising=False)
    monkeypatch.setattr(
        routes.settings,
        "tiktok_redirect_uri",
        "http://localhost:8000/auth/tiktok/callback",
        raising=False,
    )

    response = client.get("/auth/tiktok/config-check")

    assert response.status_code == 200
    payload = response.json()
    assert payload["overall_status"] == "ok"
    assert payload["ready_for_redirect"] is True
    assert payload["ready_for_token_exchange"] is True
    assert payload["failed_checks"] == []


def test_enqueue_video_job_returns_queued():
    fake_db = MagicMock()
    app.dependency_overrides[get_db] = _override_db(fake_db)

    with patch("app.api.routes.generate_video.apply_async") as mocked_apply_async:
        response = client.post(
            "/api/video-jobs",
            json={
                "product_link": "https://example.com/product/1",
                "niche": "beauty",
            },
        )

    app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "queued"
    assert body["job_id"] == body["task_id"]
    assert fake_db.add.called
    assert fake_db.commit.called
    mocked_apply_async.assert_called_once()


def test_enqueue_batch_video_jobs_partial_success_with_default_niche():
    fake_db = MagicMock()
    app.dependency_overrides[get_db] = _override_db(fake_db)

    csv_payload = (
        "product_link,niche\n"
        "https://example.com/product/1,beauty\n"
        "https://example.com/product/2,\n"
        "not-a-url,gadgets\n"
    ).encode("utf-8")

    with patch("app.api.routes.urlopen", return_value=BytesIO(csv_payload)):
        with patch("app.api.routes._find_job_by_task_id", return_value=None):
            with patch("app.api.routes.generate_video.apply_async") as mocked_apply_async:
                response = client.post(
                    "/api/video-jobs/batch",
                    json={
                        "csv_url": "https://example.com/jobs.csv",
                        "default_niche": "default-niche",
                        "idempotency_key": "batch-001",
                    },
                )

    app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["accepted_count"] == 2
    assert body["rejected_count"] == 1
    assert body["created_count"] == 2
    assert body["reused_count"] == 0
    assert len(body["jobs"]) == 2
    assert body["jobs"][0]["reused"] is False
    assert body["rejected"][0]["error"] == "Invalid product_link URL"
    assert mocked_apply_async.call_count == 2


def test_enqueue_batch_video_jobs_reuses_existing_jobs_on_replay():
    fake_db = MagicMock()
    app.dependency_overrides[get_db] = _override_db(fake_db)

    csv_payload = (
        "product_link,niche\n"
        "https://example.com/product/1,beauty\n"
        "https://example.com/product/2,beauty\n"
    ).encode("utf-8")

    existing_job_1 = SimpleNamespace(
        id="job-existing-1",
        task_id="task-existing-1",
        status=JobStatus.queued,
    )
    existing_job_2 = SimpleNamespace(
        id="job-existing-2",
        task_id="task-existing-2",
        status=JobStatus.processing,
    )

    with patch("app.api.routes.urlopen", side_effect=lambda *_args, **_kwargs: BytesIO(csv_payload)):
        with patch(
            "app.api.routes._find_job_by_task_id",
            side_effect=[None, None, existing_job_1, existing_job_2],
        ):
            with patch("app.api.routes.generate_video.apply_async") as mocked_apply_async:
                first_response = client.post(
                    "/api/video-jobs/batch",
                    json={
                        "csv_url": "https://example.com/jobs.csv",
                        "idempotency_key": "stable-key",
                    },
                )
                second_response = client.post(
                    "/api/video-jobs/batch",
                    json={
                        "csv_url": "https://example.com/jobs.csv",
                        "idempotency_key": "stable-key",
                    },
                )

    app.dependency_overrides.clear()

    assert first_response.status_code == 200
    first_body = first_response.json()
    assert first_body["accepted_count"] == 2
    assert first_body["created_count"] == 2
    assert first_body["reused_count"] == 0

    assert second_response.status_code == 200
    second_body = second_response.json()
    assert second_body["accepted_count"] == 2
    assert second_body["created_count"] == 0
    assert second_body["reused_count"] == 2
    assert second_body["jobs"][0]["reused"] is True
    assert second_body["jobs"][1]["reused"] is True
    assert mocked_apply_async.call_count == 2


def test_enqueue_batch_video_jobs_rejects_over_limit():
    fake_db = MagicMock()
    app.dependency_overrides[get_db] = _override_db(fake_db)

    data_lines = ["product_link,niche"]
    for idx in range(101):
        data_lines.append(f"https://example.com/product/{idx},beauty")
    csv_payload = "\n".join(data_lines).encode("utf-8")

    with patch("app.api.routes.urlopen", return_value=BytesIO(csv_payload)):
        response = client.post(
            "/api/video-jobs/batch",
            json={
                "csv_url": "https://example.com/jobs.csv",
                "default_niche": "beauty",
            },
        )

    app.dependency_overrides.clear()

    assert response.status_code == 400
    assert "exceeds limit 100" in response.json()["detail"]


def test_get_video_job_status_found_returns_telemetry_fields():
    job = SimpleNamespace(
        id="job-1",
        task_id="job-1",
        status=JobStatus.completed,
        current_step="pipeline_completed",
        started_at=None,
        finished_at=None,
        duration_ms=1200,
        provider_cost_estimate=0.25,
        result_payload={"status": "completed"},
        error_message=None,
    )

    fake_db = MagicMock()
    fake_db.query.return_value.filter.return_value.first.return_value = job
    app.dependency_overrides[get_db] = _override_db(fake_db)

    response = client.get("/api/video-jobs/job-1")

    app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "completed"
    assert body["current_step"] == "pipeline_completed"
    assert body["duration_ms"] == 1200
    assert body["provider_cost_estimate"] == 0.25


def test_get_video_job_status_not_found():
    fake_db = MagicMock()
    fake_db.query.return_value.filter.return_value.first.return_value = None
    app.dependency_overrides[get_db] = _override_db(fake_db)

    response = client.get("/api/video-jobs/missing")

    app.dependency_overrides.clear()

    assert response.status_code == 404
    assert response.json()["detail"] == "Job not found"


def test_list_video_jobs_filters_by_status_and_window_hours():
    jobs = [
        SimpleNamespace(
            id="job-2",
            task_id="job-2",
            status=JobStatus.processing,
            current_step="pipeline_retrying",
            started_at=None,
            finished_at=None,
            duration_ms=None,
            provider_cost_estimate=None,
            result_payload=None,
            error_message="Retry 1/3: timeout",
        ),
        SimpleNamespace(
            id="job-1",
            task_id="job-1",
            status=JobStatus.processing,
            current_step="pipeline_started",
            started_at=None,
            finished_at=None,
            duration_ms=None,
            provider_cost_estimate=None,
            result_payload=None,
            error_message=None,
        ),
    ]
    fake_query = MagicMock()
    fake_query.filter.return_value = fake_query
    fake_query.order_by.return_value = fake_query
    fake_query.limit.return_value = fake_query
    fake_query.all.return_value = jobs

    fake_db = MagicMock()
    fake_db.query.return_value = fake_query
    app.dependency_overrides[get_db] = _override_db(fake_db)

    response = client.get(
        "/api/video-jobs?status=processing&window_hours=24&current_step=pipeline_retrying&niche=beauty&sort_by=duration_ms&sort_order=asc&limit=2")

    app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 2
    assert body[0]["task_id"] == "job-2"
    assert body[0]["status"] == "processing"
    assert body[0]["current_step"] == "pipeline_retrying"
    fake_query.filter.assert_called()
    fake_query.limit.assert_called_once_with(2)


def test_list_video_jobs_rejects_invalid_limit():
    response = client.get("/api/video-jobs?limit=0")
    assert response.status_code == 422


def test_list_video_jobs_rejects_invalid_sort_by():
    response = client.get("/api/video-jobs?sort_by=unknown")
    assert response.status_code == 422


def test_dashboard_view_applies_filters_and_renders_jobs():
    jobs = [
        SimpleNamespace(
            id="job-html-1",
            niche="beauty",
            status=JobStatus.processing,
            current_step="pipeline_retrying",
            duration_ms=1900,
            created_at="2026-03-26 10:00:00+00:00",
            error_message="Retry 1/3: timeout",
        )
    ]
    jobs_query = MagicMock()
    jobs_query.filter.return_value = jobs_query
    jobs_query.order_by.return_value = jobs_query
    jobs_query.limit.return_value = jobs_query
    jobs_query.all.return_value = jobs

    fake_db = MagicMock()
    fake_db.query.side_effect = [
        jobs_query,
        _QueryChain(scalar_values=[5]),
        _QueryChain(scalar_values=[1]),
        _QueryChain(scalar_values=[2]),
        _QueryChain(scalar_values=[1]),
        _QueryChain(scalar_values=[1]),
        _QueryChain(all_values=[[("beauty", 5, 3, 1)]]),
    ]
    app.dependency_overrides[get_db] = _override_db(fake_db)

    response = client.get(
        "/api/dashboard/view?status=processing&window_hours=24&current_step=pipeline_retrying&niche=beauty&sort_by=duration_ms&sort_order=asc&limit=1")

    app.dependency_overrides.clear()

    assert response.status_code == 200
    assert "name=\"status\"" in response.text
    assert "value=\"24\"" in response.text
    assert "value=\"pipeline_retrying\"" in response.text
    assert "value=\"beauty\"" in response.text
    assert "name=\"sort_by\"" in response.text
    assert "name=\"sort_order\"" in response.text
    assert "value=\"1\"" in response.text
    assert "job-html-1" in response.text
    assert "pipeline_retrying" in response.text
    assert "1900" in response.text
    assert "Retry 1/3: timeout" in response.text
    assert "Top Niches" in response.text
    assert "beauty" in response.text
    assert "Copy Checklist" in response.text
    assert "id=\"missing-env-snippet\"" in response.text
    assert "Connect TikTok" in response.text
    assert "href=\"/auth/tiktok/login\"" in response.text
