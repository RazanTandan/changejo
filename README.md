# ChangeJo

A small, single-user, self-hosted tool that monitors public webpages for meaningful
text changes and shows what changed.

> **Status:** V1 under construction. Milestones 1–8 complete: project skeleton, database,
> monitor API, safe page fetcher, text extraction/normalization/diff with preview,
> checks with saved history, automatic scheduled checks with restart recovery, the
> web dashboard, and optional Telegram notifications. Native-verified; Docker pending.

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

## Using the dashboard

- **Monitors** (home): every monitor with its status, last/next check, and interval.
  Refreshes every 15 seconds.
- **Add monitor**: enter a URL and press **Preview** to see exactly the text that will
  be tracked. Then choose a name and how often to check, and **Save**. The first check
  runs right away and becomes the baseline (no change is reported for it). An invalid
  or blocked URL (for example a private network address) cannot be saved. If the site
  itself fails (timeout, error page, not HTML), you can still save it; failed checks
  are shown in its history and retried at the normal interval.
- **Monitor page**: **Check now**, **Pause**/**Resume**, **Edit** (name, interval),
  **Change URL** (starts a new baseline), and **Delete** (asks for confirmation; removes
  all history). Tabs show detected **Changes**, the **Check history** (including
  errors), and **Saved versions** of the page text.
- **Settings**: whether Telegram notifications are set up, and a button to send a
  test message (see [Telegram notifications](#telegram-notifications-optional)).
- **Change page**: what changed, as lines added (+) and removed (−), plus the full
  previous and current text.

Page text from monitored sites is always displayed as plain text, never as HTML.

## Telegram notifications (optional)

When a monitored page **changes**, ChangeJo can send you a Telegram message with
the monitor's name, its URL, when the change was detected, how many lines
changed, and (optionally) a link to the change page. Page text is never sent.
Baselines, unchanged checks, and failed checks send nothing.

Set-up (about 5 minutes):

1. **Create a bot.** In Telegram, open a chat with **@BotFather**, send
   `/newbot`, and follow the questions. BotFather replies with a **token** like
   `123456789:AAH...`. Treat it like a password.
2. **Start a chat with your bot.** Open the link BotFather gave you
   (`t.me/<your_bot>`) and press **Start** (a bot can't message you first).
3. **Find your chat ID.** Open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` in your browser (replace
   `<TOKEN>`). Look for `"chat":{"id":123456789` and copy the number. Use
   `getUpdates`, not `getMe`: `getMe` shows the *bot's own* ID, and a bot
   can't message itself (Telegram answers "Forbidden: the bot can't send
   messages to the bot"). Don't copy `update_id` or `message_id` either:
   only the `id` inside `"chat"` works (a wrong number gets "Bad Request:
   chat not found"). If the list is empty, send your bot any message and
   reload. For a group, add the
   bot to the group; group IDs are negative, like `-1001234567890`. This puts the
   token in your browser history, so do it in your own browser only.
4. **Configure** in the `.env` file in the project root (create it from
   `.env.example`):

   ```bash
   APP_TELEGRAM_BOT_TOKEN=123456789:AAH...
   APP_TELEGRAM_CHAT_ID=123456789
   APP_PUBLIC_BASE_URL=http://127.0.0.1:3000   # optional: link in each message
   ```

5. **Restart the backend**, open **Settings** in the dashboard, and press
   **Send test message**.

Notes:

- The token is read only from the environment. It is never stored in the
  database, returned by the API, or written to logs (Telegram's address contains
  the token, so error messages are written without it).
- If Telegram is down or the settings are wrong, checks still work and are
  saved normally; the failure is written to the backend log as a warning.
  Missed messages are not re-sent.
- Messages are sent in the background after the result is saved, so a slow
  Telegram never delays checks. They go out one at a time, at least a second
  apart (Telegram's limit per chat); if Telegram says "too many requests", the
  message is retried once after the wait it asks for.
- If Telegram is slow or down while many pages change, at most 20 messages wait
  to be sent; further ones are skipped (a warning is logged for each).
- The link only works on a device that can reach your dashboard (for example the
  same computer). Telegram itself never opens it: link previews are turned off.
- Invalid values (a malformed token or chat ID, only one of the two set) stop the
  backend at startup with a clear message that does not include the token.

## Try the safe fetcher

Fetches a URL with exactly the app's security rules and prints the result
(saves nothing):

```bash
cd backend
uv run python -m app.tools.fetch https://www.python.org/
uv run python -m app.tools.fetch http://169.254.169.254/   # blocked: private address
```

## Preview a page

`POST /api/monitors/preview` with `{"url": "https://..."}` fetches the page safely and
returns the text a monitor would track (nothing is saved). Try it in the interactive
API docs: http://127.0.0.1:3000/api/docs (development mode).

## How page text is extracted

- Removed: `<head>` (the `<title>` is returned separately), scripts, styles, `noscript`,
  `template`, SVG, iframes, embedded objects, comments, and elements hidden with the
  `hidden` attribute or an inline `display:none` / `visibility:hidden` style.
- Kept on purpose: navigation, headers, footers, tables, and lists. Guessing which parts
  "matter" could hide real changes; the trade-off is that menu changes count as changes.
- Block elements (paragraphs, list items, headings, table rows) become lines; inline
  elements (links, bold text) stay within their line; table cells are joined with ` | `.
- Normalization only removes formatting noise (line endings, Unicode forms, non-breaking
  and repeated spaces, invisible characters, extra blank lines). Words, numbers, dates,
  and line order are never changed.
- The fingerprint is SHA-256 of the normalized text; diffs are standard unified diffs.
  Diff work is bounded: if a change spans more than 5,000 lines, the changed block is
  shown as replaced as a whole (still correct, less precise) instead of being compared
  line by line, which could take very long on hostile pages.
- The preview warns when a page has very little text (under 500 characters), which
  usually means its content is loaded with JavaScript.
- Limitation: the page is read as static HTML. Text that a site adds with JavaScript is
  not seen, and CSS layout is not computed (adjacent inline elements styled as separate
  blocks can appear joined, e.g. `GitHubRepository`). The preview warns when a page
  appears to need JavaScript.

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

## How a check works

Monitors are checked automatically (see "Scheduling" below);
`POST /api/monitors/{id}/check` checks one right away. Each check:

1. Records a check run (`running`), then fetches the page with no database transaction
   open, and extracts and normalizes its text.
2. Compares the SHA-256 fingerprint with the latest saved text for the monitor's
   current URL:
   - nothing saved yet → **baseline** (saved; no change reported);
   - same fingerprint → **unchanged** (nothing new saved);
   - different → **changed**: the new text and a change event with a diff are saved
     together (all or nothing).
3. A failed fetch is recorded as a **failed** run with an error code. It never replaces
   or deletes saved text.
4. The next check is due one interval after this check started.

Rules:

- One check per monitor at a time (a second request gets `409 check_in_progress`).
  Paused monitors are not checked (`409 monitor_paused`).
- Editing the URL starts a new baseline. If the URL is edited *during* a check, that
  check's result is discarded (`url_changed`). Deleting a monitor during a check saves
  nothing.
- If the extraction rules change in a new version, the next check starts a new baseline
  rather than reporting a change that is not on the page.
- Checks interrupted by a crash are marked failed (`interrupted`) at the next startup.

History: `GET /api/monitors/{id}/checks`, `/observations`, `/changes` (newest first;
`limit` 1–200, `offset`), `GET /api/observations/{id}` (full saved text), and
`GET /api/changes/{id}` (diff plus previous and current text).

## Scheduling

- The schedule is stored in the database (`next_check_at` on each monitor), not in
  memory. Every `APP_SCHEDULER_POLL_INTERVAL_SECONDS` (default 30) the scheduler looks
  for active monitors that are due and checks them, most overdue first, at most
  `APP_MAX_CONCURRENT_CHECKS` (default 4) at a time.
- New, resumed, and URL-changed monitors are checked right away (no wait for the poll).
- After a restart, the first look happens immediately, so anything that became due while
  the backend was down is checked. Missed checks are **not** replayed one by one: an
  overdue monitor is checked once, and its next check is one interval later.
- A failed check is retried at the monitor's normal interval (no rapid retries).
- Stopping the backend: running checks get `APP_SHUTDOWN_GRACE_SECONDS` (default 10) to
  finish; any still running are stopped, recorded as `interrupted`, and checked again
  after the next start.
- Run **one** backend process only. The scheduler is not designed for several copies.
- `APP_SCHEDULER_ENABLED=false` turns automatic checks off (for troubleshooting).

## Database

SQLite file at `data/monitor.db` (git-ignored). The backend applies pending schema
migrations automatically at startup. Manual migration commands, from `backend/`:

```bash
uv run alembic upgrade head                          # apply migrations
uv run alembic check                                 # models and migrations in sync?
uv run alembic revision --autogenerate -m "message"  # create a migration after changing models
```

## Code quality checks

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
npm test                    # Vitest (unit and component tests)
npm run typecheck
npm run build
```

## Known limitations

- Fetches pages with plain HTTP requests only. Pages that require JavaScript rendering,
  a login, or that block automated requests cannot be monitored.
- **Change URL** on a monitor's page does not show a preview first (Add monitor does).
  Its first check runs right away; if the new URL is blocked or fails, that shows in
  the monitor's status and check history.
- The dashboard is not live-pushed: it refreshes every 10–15 seconds (and when the
  browser tab becomes visible again).
- Unknown monitor/change IDs show a "not found" page in the browser, but the HTTP
  status of that page is still 200 (the check happens client-side).
