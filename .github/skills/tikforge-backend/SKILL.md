---
name: tikforge-backend
description: "Use when working on TikForge backend or backend planning: FastAPI endpoint/API, Celery worker/task, SQLAlchemy model/schema, Alembic migration, Docker Compose debug, queue/job status flow, roadmap/sprint backlog, KPI, risk mitigation. Vietnamese triggers: lo trinh, ke hoach, sprint, backlog, hang doi, migration, dashboard."
---

# TikForge Backend Skill

## When To Use

Use this skill when the request involves:

- API changes in `backend/app/api/`.
- Job lifecycle or worker behavior in `backend/app/tasks/`.
- Data model/schema updates in `backend/app/models/` and `backend/app/schemas/`.
- Migration updates in `backend/alembic/versions/`.
- Service startup or compose issues (`docker compose up --build`).

Also use this skill for Phase 1-4 delivery planning tasks when the request asks for:

- Roadmap breakdown by milestone/sprint.
- Backlog with role-friendly tasks.
- KPI and acceptance criteria.
- Risk register with mitigation and fallback.

## Core Constraints

- Keep `VideoJob` lifecycle states consistent:
  - queued -> processing -> completed|failed
- Do not break existing endpoint paths and response fields unless requested.
- If model fields change, update schema and migration in the same task.
- Keep HTTP errors explicit (404 for missing job, 422 for validation, 500 only for unexpected failures).
- Prioritize the smallest shippable increment for the current phase.
- Prefer incremental evolution over large rewrites.
- Separate must-have and nice-to-have items in every plan.
- Keep recommendations measurable with explicit KPI targets and acceptance criteria.

## Roadmap Phase Mapping

- Phase 1 (0-3 months): internal MVP build and test.
- Phase 2 (4-6 months): SaaS beta launch.
- Phase 3 (7-12 months): scaling and growth.
- Phase 4 (13-24 months): expansion and monetization.

## Implementation Workflow

1. Inspect impacted route/model/task files first.
2. Apply smallest possible changes.
3. Update related schemas and migration if data shape changes.
4. Verify startup and queue flow assumptions.
5. Summarize changed files and behavior impact.

For roadmap/planning requests, use this workflow:

1. Determine current phase and explicit business target.
2. Translate target into 1-2 week milestones with owner-friendly tasks.
3. Define technical scope: API, worker/queue, data model/migrations, ops/deployment.
4. Define product scope: dashboard UX outcomes, pricing/billing implications, analytics.
5. Add top-3 risks with mitigation and fallback options.
6. Provide measurable KPI and acceptance criteria.

## Required Planning Output Format

When the user asks for planning/execution output, return sections in this order:

1. Phase Goal
2. Assumptions
3. Execution Plan (by milestone)
4. Engineering Backlog (prioritized)
5. KPI and Success Criteria
6. Risks and Mitigations
7. Next 7-Day Action List

## Fast Checks

- Health: `GET /api/health`
- Enqueue: `POST /api/video-jobs`
- Status: `GET /api/video-jobs/{task_id}`
- Dashboard: `GET /api/dashboard`

## Common Pitfalls

- Updating model but forgetting Alembic migration.
- Returning enum objects instead of string values in response payloads.
- Not committing DB session after status transitions in worker.
- Breaking compose by changing env assumptions without updating `.env.example`.
