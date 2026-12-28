# ChangeJo — agent guide

The V1 specification is `PROJECT_MASTER_HANDOFF_V1_TO_V3.md`; the V2/V3 specification is
`V2_V3_PRODUCT_ROADMAP.md`. Both are kept locally by the founder, not in git. V1 is complete
(`docs/v1-release-report.md`). V2 is complete (`docs/v2-release-report.md`); the founder
approved starting V3 on 28 Dec 2026 (design: `docs/v3-design.md`). Build V3 only (no
features beyond the roadmap). Read the relevant specification before starting a
milestone; it is the source of truth for scope and security, together with the decisions below.

## Founder decisions (beyond the handoff)

- Develop and verify natively (uv + npm); Docker Compose (`compose.yaml`,
  `backend/Dockerfile`, `frontend/Dockerfile`, added in Milestone 9) is how the app
  is deployed. After changing dependencies, Dockerfiles or settings, rebuild and check
  it: `docker compose up -d --build`, then `docker compose ps` shows both healthy.
  Docker Desktop is a per-user install: if `docker` isn't on the PATH in a shell, it
  is in `%LOCALAPPDATA%\Programs\DockerDesktop\resources\bin`.
- Docker security: only the frontend is published, on 127.0.0.1; the backend has no
  published port. Containers run as non-root with read-only root filesystems and
  `cap_drop: ALL`; secrets come from `.env` at runtime, never baked into images.
- Browser talks only to Next.js; `frontend/app/api/[...path]/route.ts` proxies `/api/*`
  to the backend server-side. Backend is never browser-facing; CORS empty by default.
- Telegram config via environment variables only (no token stored in the DB).
- Check interval bounds: 300 s .. 604800 s (configurable).
- One git commit per milestone. Stop for founder approval after each milestone.
- Founder is learning: explain concepts briefly before implementing them.
- Dev auto-reload does not take effect when uvicorn is launched as a background
  process on this Windows machine (no console -> reload never completes). After
  changing backend code, restart the background server explicitly before testing live.

## Layout

- `backend/` — FastAPI, Python 3.14, uv. Config in `app/core/config.py` (env prefix
  `APP_`, root `.env`). Tests in `app/tests/`. Run with `uv run python -m app`.
  DB: SQLAlchemy models in `app/db/models.py`; Alembic migrations in
  `app/db/migrations/versions/` (applied automatically at startup). After changing a
  model, autogenerate a migration and review it; `test_models_and_migrations_are_in_sync`
  fails otherwise.
- `frontend/` — Next.js 16 App Router + TypeScript. This Next.js version differs from
  older ones: read `frontend/AGENTS.md` and `frontend/node_modules/next/dist/docs/`.

## Commands (run before reporting a milestone)

Backend (from `backend/`): `uv run ruff check app`, `uv run ruff format --check app`,
`uv run mypy app`, `uv run pytest`.
Frontend (from `frontend/`): `npm run lint`, `npm run format:check`, `npm run typecheck`,
`npm test`, `npm run build`.

## Rules

- Never claim a check passed without running it and seeing it pass.
- Never weaken SSRF/security controls to make tests pass.
- Only `app/services/safe_fetcher.py` may contact monitored websites.
  `app/services/notifications.py` contacts only the fixed Telegram API host, and must
  never put library exception text, tracebacks or the request URL (it contains the bot
  token) into errors or logs; `test_notifications.py` checks this. Security tests in
  `app/tests/test_safe_fetcher.py` were mutation-checked (each control removed -> some
  test fails); keep it that way when changing the fetcher.
- Manual fetch check: `uv run python -m app.tools.fetch <url>` (from `backend/`).
- Backup/restore: `uv run python -m app.tools.backup create|verify|restore` (logic in
  `app/db/backup.py`). Never back up by copying `monitor.db` (WAL). The tests in
  `app/tests/test_backup.py` were mutation-checked; keep it that way.
- When editing files with scripts on Windows, always read/write bytes as UTF-8 with LF;
  `test_repository_hygiene.py` enforces this.
- Treat fetched page text as untrusted; never render it as HTML.
- Any unit of work that reads rows and then writes based on them must start with
  `begin_write(session)` (`app/db/session.py`); otherwise SQLite allows lost updates
  (see `test_begin_write_prevents_lost_updates`). Never hold a transaction open while
  fetching a website.
- Product name: ChangeJo (chosen by the founder; may be renamed later). No logo or LICENSE until the founder decides.
