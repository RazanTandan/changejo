# Webpage Change Monitor (working name)

A small, single-user, self-hosted tool that monitors public webpages for meaningful
text changes and shows what changed.

> **Status:** V1 under construction. Milestones 1�2 complete: project skeleton, database,
> and monitor API (create/list/edit/pause/resume/delete). Page fetching and change
> detection are not implemented yet.

> **Security:** This app has **no authentication**. Run it only on your own machine
> (`127.0.0.1`) or a trusted private network. Never expose it to the public internet.

## Architecture

```
Browser ──> Next.js (127.0.0.1:3000) ──/api proxy──> FastAPI backend (127.0.0.1:8000) ──> SQLite
```

- `frontend/` — Next.js + React + TypeScript dashboard. Its `/api/*` route forwards
  requests to the backend server-side; the browser never calls the backend directly.
- `backend/` — FastAPI modular monolith (Python, managed with [uv](https://docs.astral.sh/uv/)).

## Prerequisites

- Python 3.14 and uv
- Node.js 24+ and npm

Docker support is planned for a later milestone.

## Run locally (development)

```bash
# optional: copy and edit configuration
cp .env.example .env

# terminal 1 — backend on http://127.0.0.1:8000
cd backend
uv sync
uv run python -m app

# terminal 2 — frontend on http://127.0.0.1:3000
cd frontend
npm ci
npm run dev
```

Open http://127.0.0.1:3000. API docs (development only): http://127.0.0.1:3000/api/docs

## Database

SQLite file at `data/monitor.db` (git-ignored). The backend applies pending schema
migrations automatically at startup. Manual migration commands, from `backend/`:

```bash
uv run alembic upgrade head                          # apply migrations
uv run alembic check                                 # models and migrations in sync?
uv run alembic revision --autogenerate -m "message"  # create a migration after changing models
```

## Checks

```bash
# backend
cd backend
uv run ruff check app        # lint (includes security rules)
uv run ruff format --check app
uv run mypy app              # strict type check
uv run pytest                # tests

# frontend
cd frontend
npm run lint
npm run format:check        # Prettier
npm test                    # Vitest (proxy tests)
npm run typecheck
npm run build
```

## Known limitations

- Fetches pages with plain HTTP requests only. Pages that require JavaScript rendering,
  a login, or that block automated requests cannot be monitored.
