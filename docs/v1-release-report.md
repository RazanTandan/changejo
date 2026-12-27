# ChangeJo V1 — release report (Milestone 10)

Date: 27 Dec 2026. Code verified: commit `4b78d16` (the Milestone 10 commit changes
only documentation). Everything below was run and observed on that date unless a
section says otherwise.

## 1. What was built

A single-user, self-hosted webpage change monitor:

- Add a public `http(s)` page, **preview** the text that will be monitored, save it
  with a check interval (5 minutes to 7 days by default).
- The first successful check becomes the **baseline**; later checks are marked
  **unchanged**, **changed** (with a saved version and a readable unified diff) or
  **failed** (the last good text is kept).
- Automatic **scheduled checks** that survive restarts (missed checks run once at
  startup, never piled up), with no overlapping checks of one monitor.
- A **web dashboard**: monitor list, monitor detail with check history, saved
  versions and changes, change page with diff, edit, change URL (new baseline),
  pause/resume, delete.
- Optional **Telegram** message for each change.
- **Backup / verify / restore** command, safe while the app runs.
- **Docker Compose** deployment, plus native development with uv and npm.

## 2. Deliberately not in V1

From the plan's exclusions: pages that need JavaScript or a browser, logins and
cookies, crawling or bulk import, CSS/XPath selectors, JSON/API monitoring, AI
features, multiple users or authentication, hosted/SaaS features, notification
channels other than Telegram, anti-bot evasion, queues or multiple backend replicas.
No LICENSE file and no logo (founder decisions).

## 3. Structure and architecture

```
Browser ──> Next.js (frontend, port 3000) ──/api proxy──> FastAPI (backend, port 8000) ──> SQLite
                                                              │
                                                              └─ safe fetcher ──> public websites
                                                              └─ notifications ──> Telegram API (optional)
```

- `backend/` — FastAPI (Python 3.14), SQLAlchemy + Alembic, SQLite in WAL mode,
  APScheduler. `app/services/safe_fetcher.py` is the only code that contacts
  monitored websites; `app/services/notifications.py` contacts only Telegram.
- `frontend/` — Next.js 16 App Router, React 19, TypeScript. The browser talks only
  to Next.js; `app/api/[...path]/route.ts` forwards `/api/*` to the backend.
- `compose.yaml`, `backend/Dockerfile`, `frontend/Dockerfile` — the deployment.
- Details: README sections "Architecture", "How a check works", "Scheduling".

## 4. Commands

| Task | Command |
|---|---|
| Install and start (Docker) | `cp .env.example .env` (optional), then `docker compose up -d --build` |
| Status / logs | `docker compose ps`, `docker compose logs -f` |
| Stop / start again | `docker compose down` / `docker compose up -d` |
| Apply `.env` changes | `docker compose up -d` (not `restart`) |
| Run natively | `cd backend && uv sync && uv run python -m app`; `cd frontend && npm ci && npm run dev` |
| Backend checks (in `backend/`) | `uv run ruff check app`, `uv run ruff format --check app`, `uv run mypy app`, `uv run pytest` |
| Frontend checks (in `frontend/`) | `npm run lint`, `npm run format:check`, `npm run typecheck`, `npm test`, `npm run build` |
| Backup / verify / restore | `uv run python -m app.tools.backup create\|verify FILE\|restore FILE` (Docker: README "Backup and restore") |
| Try the fetcher | `uv run python -m app.tools.fetch <url>` |

## 5. Tests run and their results

| Check | Result |
|---|---|
| Backend lint, format, types | ruff: all checks passed; 65 files formatted; mypy: no issues in 65 files |
| Backend tests | **488 passed** (56 s) |
| Of which fetcher / URL / address security tests | 224 passed |
| Frontend lint, format, types | no errors |
| Frontend tests | **55 passed** (10 files) |
| Frontend production build | succeeded |
| Known vulnerabilities in dependencies | npm audit: 0; pip-audit (production Python packages): 0 |
| Fresh install from a new `git clone` of GitHub, README commands | both containers healthy 21 s after `docker compose up -d --build` |
| API acceptance script on the fresh install | 13/13 items passed (after fixing errors in the script, not the app) |
| Real browser (Edge, headless), full user workflow | 15/15 steps passed; no console errors, page errors or failed requests |

Images built from the clean clone and from the working folder contain the same files
(backend byte-identical; the frontend differs only in values Next.js generates
randomly on every build: its build ID and internal keys), so no local caches or
`.env` files get into the images.

## 6. SSRF protection and evidence

Controls (README "Fetch security"): only `http`/`https` and ports 80/443/8080/8443;
every DNS answer must be a public address; local and internal names refused by name;
the connection is pinned to the checked address (no DNS rebinding); every redirect
is re-validated; time, size and decompression limits; HTML only; no cookies,
credentials or proxies.

Evidence:

- 224 tests, mutation-checked: each control was removed once and some test failed.
- Live, from inside Docker on the fresh install, 14/14 internal targets refused:
  `backend:8000`, `frontend:3000`, `127.0.0.1`, `localhost`, `host.docker.internal`,
  `169.254.169.254`, `10.0.0.1`, `192.168.1.1`, `172.17.0.1` (Docker gateway),
  `[::1]`, `2130706433` and `0x7f000001` (disguised `127.0.0.1`), port 22.
- Not tested live: a public redirect *into* the internal network. Public redirect
  services refuse to redirect to private addresses themselves (HTTP 403). This case
  is covered by the fetcher tests; a normal public redirect was followed live.
- Network: the dashboard answered on `127.0.0.1` only, not on any of this PC's other
  6 network addresses (including Wi-Fi); the backend is not reachable from the PC
  at all (no published port).

## 7. Database and backups

- Native: `data/monitor.db` (plus `-wal`/`-shm` files while running).
- Docker: `/data/monitor.db` in the volume `changejo-data`; backups made in the
  container go to `/data/backups/`.
- Backups use SQLite's online backup and are verified before they are kept; restore
  refuses while the backend runs and keeps the old database next to it.
- Verified on the fresh install with the README's PowerShell commands: backup →
  copy to the PC → delete a monitor → restore → the monitor is back. Restore while
  running was refused. The backup copied out of Docker also passed the native
  `verify`. This found one documentation bug (see section 11).

## 8. Telegram

Setup: README "Telegram notifications". The token lives only in `.env`. Limitations:
one message per change only (not for baselines, unchanged or failed checks); at most
20 messages wait if Telegram is down; messages never contain page text.

Verified on the fresh install with a made-up token: settings were not applied by
`docker compose restart` and were applied by `docker compose up -d` (as documented);
Telegram's rejection (HTTP 401) was reported clearly; the token appeared **0 times**
in API answers and logs; the image contains no Telegram settings. A real message to
the founder's bot was verified on 25 Dec 2026 (not repeated here, to avoid messages).

## 9. Known limitations and risks

- **No login.** Safe only on this PC or a trusted private network; never put it on
  the internet.
- Plain HTTP fetching only: pages built with JavaScript, behind a login, or that
  block automated requests cannot be monitored (seen live: httpbin.org answered 403).
- Backups are manual. Without regular backups copied off the PC, a disk failure
  loses all history.
- Containers stopped by hand stay stopped after a reboot; Docker Desktop must be set
  to start at sign-in. (Seen live: the founder's ChangeJo had been stopped since
  25 Dec. Both exited normally, not by crashing, and did not come back when Docker
  restarted, so they were most likely stopped by hand, e.g. from Docker Desktop.)
- `compose.yaml` uses fixed image names (`changejo-*:local`). Building a second copy
  of the project on the same PC (as this release check did) replaces them; the
  first copy then uses the new images on its next `docker compose up -d`.
- Dependencies are pinned and had no known vulnerabilities on 27 Dec 2026; that
  changes over time, so update and re-check them now and then.
- The dashboard refreshes every 10–15 s rather than live; other small UI limits are
  in the README "Known limitations".

## 10. Acceptance checklist (plan section 13.5)

| # | Item | Result | Evidence |
|---|---|---|---|
| 1 | Fresh install with documented Docker commands | ✅ | New clone from GitHub, README commands, healthy in 21 s |
| 2 | Data survives container restart | ✅ | Same counts after `restart`, after `down` + `up -d`, and after restarting Docker Desktop (containers came back by themselves) |
| 3 | Preview a public page | ✅ | API and browser: title, final URL, extracted text |
| 4 | Create a monitor | ✅ | API (201) and browser |
| 5 | First check = baseline, no change alert | ✅ | Automatic first check right after saving: `baseline`, 0 changes |
| 6 | Unchanged page marked unchanged | ✅ | example.com second check: `unchanged` |
| 7 | Changed page → saved version + readable diff | ✅ | Wikipedia random article: `changed`, unified diff, shown coloured in the browser |
| 8 | Failed fetch keeps previous text | ✅ | Backend cut off from the network: check `failed` (`dns_error`), last success time and saved text unchanged |
| 9 | History shows successes and failures | ✅ | Check history: baseline, unchanged, failed with a plain-language error |
| 10 | Pause and resume | ✅ | Paused: no next check, Check now refused (409) / disabled; resumed: next check set |
| 11 | Edit name and interval | ✅ | API and browser; interval below the minimum refused (422) |
| 12 | URL edit warns about a new baseline | ✅ | Browser: explanation in the form and a confirmation dialog |
| 13 | Delete a monitor and its history | ✅ | Monitor, its checks, versions and changes all 404 afterwards; browser confirmation names "all of its history" |
| 14 | Scheduler recovers after backend restart | ✅ | Check due 12:42:51 missed while stopped; ran once 3 s after startup, next one a minute later |
| 15 | No overlapping checks of one monitor | ✅ | Two simultaneous "check now": one ran, one refused (409) |
| 16 | Telegram works if included; app works without it | ✅ | Fresh install without Telegram works; fake token handled safely; real message verified 25 Dec |
| 17 | SSRF and resource-limit tests pass | ✅ | 224 tests; 14/14 internal targets refused live in Docker |
| 18 | Backup and restore instructions verified | ✅ after fix | README commands run as written; one missing step found and fixed (section 11) |
| 19 | No secrets committed or returned by APIs | ✅ | Whole git history (22 commits) scanned: only the fake test tokens; plan document and `.env` never committed; fake token never in API answers or logs |
| 20 | Docs explain HTTP-only limits and no-login risk | ✅ | README top "Security" note and "Known limitations" |

## 11. Changes in this milestone, and decisions for the founder

Found and fixed (documentation only; no code changed):

- README, Docker backup: the copy command failed on a Docker-only install because
  the `data/docker-backups` folder did not exist. The README now creates it first.
- README: new troubleshooting row for "didn't come back after a restart"; "backups
  are not automatic" added to Known limitations; status line now says Milestones
  1–10 and links this report.

Decisions that are yours:

- Restart your own ChangeJo (`docker compose up -d` in the project folder). It has
  been stopped since 25 Dec; your data is intact in its volume.
- Push the Milestone 10 commit to GitHub.
- Still open from the plan: licence, final name, logo; public hosting and logins
  (both outside V1); what V2 should contain.
