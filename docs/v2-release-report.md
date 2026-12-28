# ChangeJo V2 — release report (V2 milestone 5)

Date: 28 Dec 2026. Code verified: V2 milestone 4 (commit `61136b0`) plus this
milestone's changes (two small retry hints in the dashboard, tests, documentation).
Everything below was run and observed on that date unless a section says otherwise.
Design and decisions: [v2-design.md](v2-design.md). V1: [v1-release-report.md](v1-release-report.md).

## 1. V1 behavior preserved

- Existing monitors keep watching the whole page with V1's text rules; after the
  upgrade their next check compares with the last V1 version (no new baseline, no
  change reported for upgrading). Shown on a copy of the real V1 database (section 8).
- Full-page HTML stays the default for new monitors; the V1 API fields keep their
  meaning (V2 only adds fields), so a V1 client still works.
- Unchanged since V1: the address and URL rules of the fetcher, Telegram
  (`notifications.py` has no V2 changes), backup/restore, the Docker set-up.

## 2. What V2 added, and what was left out

| Milestone | Added |
|---|---|
| V2-0 | Audit of V1, design, decisions (approved) |
| V2-1 | Extraction settings per monitor and per saved version; additive migration |
| V2-2 | Part of a page by **CSS selector** or **XPath**: preview with match count, invalid expression vs. no match, time-limited worker processes |
| V2-3 | **JSON APIs**: whole JSON (compared as data) or **JSONPath** (RFC 9535), through the same safe fetcher |
| V2-4 | **Reliability**: failure categories, at most 2 retries (about 1 and 5 min, ±20 %), `Retry-After`, retry state in the database, one request per website at a time 2 s apart, ETag/Last-Modified with 304 = unchanged, diagnostics in the dashboard |
| V2-5 | Upgrade verification (this report), retry hints on the dashboard and monitor page, README "Upgrading" with rollback |

Deliberately not in V2 (roadmap): JavaScript rendering or browsers, logins, API
keys or custom headers, AI, more users, queues (Redis, Celery). JSONPath without the
regular-expression functions (`match`, `search`). Ignore rules, normalization
profiles and better diffs are V3.

## 3. Architecture

Unchanged from V1 (see V1 report section 3): browser → Next.js (`/api` proxy) →
FastAPI → SQLite. New backend modules: `services/extraction_config.py`,
`services/extraction_runner.py` (worker processes with a hard time limit),
`services/json_content.py`, `services/retry_policy.py`, `services/host_pacing.py`.
`services/safe_fetcher.py` is still the only code that contacts monitored websites;
JSON uses it too.

## 4. Database migrations and upgrade

Two additive migrations: `0b0f82a0b7cd` (extraction settings) and `2fed9d6af79e`
(reliability). They only add columns with V1-equivalent defaults (design section
3.7). They run automatically at startup. Upgrade and rollback steps: README
"Upgrading" (backup first; going back means restoring that backup).

## 5. Commands

As in V1 (V1 report section 4), plus: README "Upgrading". Checks: backend
`uv run ruff check app`, `uv run ruff format --check app`, `uv run mypy app`,
`uv run pytest`; frontend `npm run lint`, `npm run format:check`, `npm run typecheck`,
`npm test`, `npm run build`.

## 6. Tests run and their results

| Check | Result |
|---|---|
| Backend lint, format, types | ruff: all checks passed; 82 files formatted; mypy: no issues in 82 files |
| Backend tests | **934 passed** (four full runs today, all passed) |
| Of which fetcher / URL / address security tests | 300 passed |
| Mutation check of the V2-4 controls (fetcher, pacing, retry policy, checks) | 48/48 caught after adding 2 tests for the 2 first missed (an overlong `Last-Modified`; clearing validators after an unexpected 304). Earlier V2 milestones were mutation-checked when they changed |
| Frontend lint, format, types | no errors |
| Frontend tests | **78 passed** (12 files) |
| Frontend production build | succeeded |
| Known vulnerabilities in dependencies | npm audit: 0; pip-audit (44 production Python packages): 0 |
| Fresh install from a clean clone, own Compose project | both containers healthy 28 s after `docker compose up -d --build` |
| V2 acceptance script on the fresh install, through the dashboard's `/api` | **22/22 passed** (after fixing the script: example.com has changed its page and asks not to be used for monitoring tests, so httpbin.org/html is used) |
| Real browser (headless Edge) on the fresh install, V2 screens | 7/7 steps passed; no console errors, page errors or server errors |

The fresh-install images were built from the same layers as the working folder's
(Docker reused every cached layer), so the git repository contains everything the
images need and nothing else gets into them.

**Flaky test, found and fixed:** `test_stress_scheduler_with_concurrent_api_changes`
failed once in an earlier full run. Its check that the stress "actually ran" required
more than 100 check runs; measured 113–165 with V2 and 112–149 with V2-3, depending
on how many monitors the random calls pause or delete. Now more than 60. The
assertion message of that one failure was not captured, so this is the most likely
explanation, not a proven one.

## 7. Security controls and evidence

- All modes (whole page, CSS, XPath, whole JSON, JSONPath) use the one safe fetcher.
- Live, from inside Docker on the fresh install: **56/56 previews refused**: 14
  internal targets (`backend:8000`, `frontend:3000`, `127.0.0.1`, `localhost`,
  `host.docker.internal`, `169.254.169.254`, `10.0.0.1`, `192.168.1.1`, `172.17.0.1`,
  `[::1]`, `[::ffff:127.0.0.1]`, `2130706433`, `0x7f000001`, port 22) × 4 modes
  (`blocked_destination` 48, `invalid_url` 8).
- **Saving such a URL through the API is accepted, as in V1** (12 of the 14; the two
  numeric forms are refused as invalid). Nothing is fetched: every check fails as
  `blocked` and is not retried (seen live). The dashboard does not offer Save after a
  blocked preview. README corrected to say exactly this.
- Expressions: invalid CSS, invalid XPath and XPath extension functions
  (`php:function`) refused (live and in tests); JSONPath regex functions refused with
  a reason. Extraction runs in worker processes with a time limit and result limits.
- Validators (ETag, Last-Modified) are sent only to the exact URL that gave them and
  only in standard forms (tests; mutation-checked). A 304 counts only if they were
  sent. Retry-After is capped at 1 hour and read only on 429/503 (tests).
- Fetched text and JSON are shown as escaped text (frontend tests, as in V1).

## 8. Backup, restore and upgrade verification

On a copy of the founder's real V1 database (2 monitors, 40 check runs, 28 saved
versions, 25 changes), in a separate Docker Compose project (own volume, port and
image names, no `.env`):

1. V1 images started; the copy restored with the README's restore commands.
2. Backup inside the container and copy out, as in README "Upgrading".
3. `docker compose up -d --build` with V2: healthy; the log shows both migrations;
   all pages load.
4. Every old row compared with the pre-upgrade backup: **96 rows, all values
   unchanged**; new columns have their defaults; integrity ok; 0 foreign-key
   problems.
5. A check through the dashboard: `unchanged` against the last V1 version.
6. V1 started on the upgraded database: refuses (`Can't locate revision`), keeps
   restarting, changes nothing.
7. Rollback as in the README (restore the pre-upgrade backup with V1): V1 healthy
   with the pre-upgrade data; the checks made under V2 are gone, as documented.
8. Upgrading again: healthy, data upgraded.

Also: a restart during a retry delay (fresh install): the retry kept its time and ran
by itself afterwards. The scheduler running a retry by itself was also seen in the
V2-4 Docker test.

## 9. Known limitations and risks

- All V1 limitations remain (V1 report section 9): **no login**, plain HTTP only,
  manual backups, fixed image names in `compose.yaml`.
- CSS and XPath see the HTML the server sends, not what JavaScript builds.
- At most 2 retries per scheduled check; a site that is down longer fails until its
  next regular check.
- 304 is used only with standard validators (an unquoted ETag, as httpbin.org sends,
  is ignored; the page is fetched in full).
- Not tested live (no public server found that does it; covered by tests): a real
  `Retry-After` header, validators and a redirect to another site, a public redirect
  into the internal network.
- A check cancelled at the exact moment it starts can leave a database connection
  unclosed (a warning only; seen once in a test, V1 behavior; not fixed).
- Six unnamed Docker volumes from 25 Dec (milestone 9 testing) are still on this PC;
  harmless, left alone.

## 10. V2 acceptance checklist (roadmap 2.12)

| # | Criterion | Status | Evidence |
|---|---|---|---|
| 1 | Existing V1 monitors work without reconfiguration | ✅ tested | Upgrade rehearsal: check `unchanged` against the V1 version |
| 2 | Full-page HTML remains default | ✅ tested | Acceptance script; migration defaults |
| 3 | CSS and XPath with preview and validation | ✅ tested | Acceptance script; browser |
| 4 | No match distinct from invalid; never falls back | ✅ tested | Preview: 0 matches + warning; check: `no_matches`, nothing saved; invalid: `invalid_expression` |
| 5 | Public JSON through the shared safe fetcher | ✅ tested | Acceptance script; 56/56 internal targets refused |
| 6 | JSONPath with a documented dialect | ✅ tested | RFC 9535 (README); filter works; regex functions refused |
| 7 | JSON types kept, arrays in order | ✅ tested | Live: numbers, booleans and order of a public API |
| 8 | Settings change warns about a new baseline | ✅ tested | Browser: warning and confirmation; API: next check `baseline` |
| 9 | Transient failures retried within limits | ✅ tested | Live 503: retries after ~1 and ~5 min (Docker); stopping after 2 retries: tests |
| 10 | Permanent failures not retried | ✅ tested | Live 404 and blocked URLs |
| 11 | 429 Retry-After handled safely | ✅ tests only | Fetcher and reliability tests (seconds, dates, cap, bad values); live 429 without the header retried |
| 12 | Retry state survives restart | ✅ tested | Restart during a retry delay (Docker); tests for restart during a retry |
| 13 | Conditional requests; 304 = unchanged | ✅ tested | Live: example.com and httpbin.org/cache |
| 14 | Validators not leaked across origins | ✅ tests only | Fetcher tests (redirect to another site), mutation-checked |
| 15 | SSRF protections cover all new modes | ✅ tested | 56/56 live; 300 tests |
| 16 | Existing history survives migration | ✅ tested | 96/96 rows unchanged on a real-data copy |
| 17 | Docker upgrade/backup procedure documented and tested | ✅ tested | README "Upgrading", rehearsed end to end including rollback |
| 18 | Backend, frontend, integration, migration, security tests pass | ✅ tested | Section 6 |

## 11. Changes in this milestone, and decisions for the founder

Changed: README (status, "Upgrading" with rollback, a troubleshooting row, the
blocked-URL wording, a 304 note, V2 limitations), `docs/v2-design.md` (`retry_at`
was missing from the table), the dashboard and monitor page (they now say when the
next check is a retry), frontend tests, this report. (The stress-test threshold in
section 6 was changed in the V2-4 commit.)

Decisions that are yours:

- Approve V2 as done.
- Upgrade your own ChangeJo (still V1 in Docker) following README "Upgrading",
  starting with a backup.
- Optional: refuse internal addresses already when a monitor is saved through the API
  (today only the dashboard prevents it; nothing is ever fetched either way).
- Then whether to start V3.
