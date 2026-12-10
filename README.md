# Webpage Change Monitor (working name)

A small, single-user, self-hosted tool that monitors public webpages for meaningful
text changes and shows what changed.

> **Status:** V1 under construction. Milestones 1–3 complete: project skeleton, database,
> monitor API (create/list/edit/pause/resume/delete), and the safe page fetcher.
> Text extraction, change detection, and scheduling are not implemented yet.

> **Security:** This app has **no authentication**. Run it only on your own machine
> (`127.0.0.1`) or a trusted private network. Never expose it to the public internet.

## Architecture

```
Browser â”€â”€> Next.js (127.0.0.1:3000) â”€â”€/api proxyâ”€â”€> FastAPI backend (127.0.0.1:8000) â”€â”€> SQLite
```

- `frontend/` â€” Next.js + React + TypeScript dashboard. Its `/api/*` route forwards
  requests to the backend server-side; the browser never calls the backend directly.
- `backend/` â€” FastAPI modular monolith (Python, managed with [uv](https://docs.astral.sh/uv/)).

## Prerequisites

- Python 3.14 and uv
- Node.js 24+ and npm

Docker support is planned for a later milestone.

## Run locally (development)

```bash
# optional: copy and edit configuration
cp .env.example .env

# terminal 1 â€” backend on http://127.0.0.1:8000
cd backend
uv sync
uv run python -m app

# terminal 2 â€” frontend on http://127.0.0.1:3000
cd frontend
npm ci
npm run dev
```

Open http://127.0.0.1:3000. API docs (development only): http://127.0.0.1:3000/api/docs

## Try the safe fetcher

Fetches a URL with exactly the app's security rules and prints the result
(saves nothing):

```bash
cd backend
uv run python -m app.tools.fetch https://www.python.org/
uv run python -m app.tools.fetch http://169.254.169.254/   # blocked: private address
```

## Fetch security (SSRF protection)

The backend fetches user-supplied URLs, so it treats them as hostile:

- Only `http`/`https`; no embedded credentials; ports 80, 443, 8080, 8443 by default
  (`APP_FETCH_ALLOWED_PORTS`).
- Hostnames are resolved once; **every** returned address must be a public internet
  address. Loopback, private, link-local (incl. cloud metadata `169.254.169.254`),
  carrier-grade NAT, multicast, reserved, and IPv4-in-IPv6 forms are refused.
  `localhost`, `*.local`, `*.internal`, and single-label names are refused by name.
- The connection is pinned to the checked addresses (no second DNS lookup), so DNS
  rebinding cannot redirect it. TLS certificates are verified against the hostname
  using Mozilla's root certificates (certifi).
- Redirects are never followed automatically; each one is re-validated from scratch
  (max `APP_FETCH_MAX_REDIRECTS`).
- Limits: total time, connect/DNS time, bytes received, and bytes after decompression
  (gzip/deflate is decompressed with a hard cap). Only HTML responses are accepted.
- No cookies, credentials, or proxy settings (`HTTP_PROXY` etc.) are used. Logs omit
  query strings and credentials.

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
