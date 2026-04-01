# TikForge AI - Service Skeleton

FastAPI + Celery + Redis + Postgres skeleton for MVP pipeline.

## Architecture

- `api` (FastAPI): receives requests, enqueues background jobs.
- `worker` (Celery): handles async jobs such as video generation pipeline.
- `redis`: Celery broker/result backend.
- `postgres`: main relational database.
- `flower`: Celery dashboard for monitoring tasks.

## Run with Docker

1. Copy env file (optional if using default values):

- Use root `.env.example` as reference for Docker Compose.
- Use `backend/.env` when running FastAPI or Alembic directly from the `backend` folder.

2. Start services:

```bash
docker compose up --build
```

`api` service runs `alembic upgrade head` before starting FastAPI.

3. Open:

- FastAPI docs: `http://localhost:8000/docs`
- Health check: `http://localhost:8000/api/health`
- Flower: internal-only by default (check with `docker compose logs flower`)

## TikTok OAuth local dev with ngrok

TikTok app registration requires public HTTPS URLs. Do not use `http://localhost:8000/auth/tiktok/callback` for your app website, Terms of Service URL, or Privacy Policy URL.

Use this split:

- App website URL: your public HTTPS site root, for example `https://your-domain.com`
- Terms URL: your public HTTPS terms page, for example `https://your-domain.com/terms`
- Privacy URL: your public HTTPS privacy page, for example `https://your-domain.com/privacy`
- OAuth redirect URI: your public HTTPS callback URL, for example `https://abc123.ngrok-free.app/auth/tiktok/callback`

Recommended local flow:

1. Start the API on port `8000`.
2. Create an HTTPS tunnel to `http://localhost:8000` with ngrok or cloudflared.
3. Put the tunnel callback URL into `TIKTOK_REDIRECT_URI`.
4. Restart the API after changing env values.
5. Check `GET /auth/tiktok/config-check` before opening `GET /auth/tiktok/login`.

Example ngrok command:

```powershell
ngrok http 8000
```

Example root `.env` values for Docker Compose:

```env
TIKTOK_CLIENT_KEY=your_real_client_key
TIKTOK_CLIENT_SECRET=your_real_client_secret
TIKTOK_REDIRECT_URI=https://abc123.ngrok-free.app/auth/tiktok/callback
```

Example `backend/.env` values for direct local backend runs:

```env
TIKTOK_CLIENT_KEY=your_real_client_key
TIKTOK_CLIENT_SECRET=your_real_client_secret
TIKTOK_REDIRECT_URI=https://abc123.ngrok-free.app/auth/tiktok/callback
```

Config source of truth:

- Docker Compose services load the root `.env` file.
- Direct `uvicorn` or Alembic runs inside `backend` load `backend/.env` unless `TIKFORGE_ENV_FILE` overrides it.

## Test queue flow

Control and deployment view: `http://localhost:8000/` (redirects to `/api/dashboard/view`)

This page now includes:

- Queue control summary (total/queued/processing/completed/failed).
- Filtering and sorting for recent jobs.
- Top niche stats and failure visibility.
- Quick operational links (`/api/health`, `/api/dashboard`, `/api/video-jobs`, `/docs`).
- Deployment runbook snippets for local docker compose startup and smoke checks.

Enqueue a job:

```bash
curl -X POST "http://localhost:8000/api/video-jobs" \
  -H "Content-Type: application/json" \
  -d '{"product_link":"https://example.com/product/1","niche":"beauty"}'
```

Check status:

```bash
curl "http://localhost:8000/api/video-jobs/<task_id>"
```

Dashboard summary JSON:

```bash
curl "http://localhost:8000/api/dashboard"
```

Credential check JSON:

```bash
curl "http://localhost:8000/api/integrations/credentials/check"
```

## Database migrations (Alembic)

Create a new migration:

```bash
cd backend
alembic revision -m "your message"
```

Apply migrations:

```bash
cd backend
alembic upgrade head
```

Run Alembic from local machine with dedicated local profile:

```powershell
cd backend
$env:TIKFORGE_ENV_FILE = ".env.alembic.local"
..\.venv\Scripts\alembic current
..\.venv\Scripts\alembic upgrade head
```

This profile targets Docker Postgres on host port `55433` by default to avoid conflicts with common local PostgreSQL ports.

If you need a different host port, set `POSTGRES_HOST_PORT` in root `.env` before running `docker compose up`.

If local Postgres credentials drift from defaults, reset to compose defaults:

```powershell
docker compose exec postgres psql -U tikforge -d tikforge -c "ALTER USER tikforge WITH PASSWORD 'tikforge';"
```

## Retry and backoff policy

- Task retries are enabled for video generation with exponential backoff.
- Configure retry policy via environment variables:
  - `CELERY_TASK_MAX_RETRIES` (default `3`)
  - `CELERY_RETRY_BASE_DELAY_SECONDS` (default `5`)
- Monitor retry/failure behavior from:
  - `GET /api/dashboard`
  - `GET /api/video-jobs`

## Suggested next steps

- Add SQLAlchemy models for `video_jobs`, `publish_logs`, `analytics_daily`.
- Add Alembic for migrations.
- Add auth (JWT/session) and tenant isolation.
- Replace placeholder task with pipeline steps (script, TTS, render, publish).
- Add observability: structured logs, retries, dead-letter queue.
