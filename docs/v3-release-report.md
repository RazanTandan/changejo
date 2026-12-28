# ChangeJo V3 — release report (V3 milestone 6)

Date: 28 Dec 2026. Code verified: V3 milestone 5 (commit `1422285`) plus this
milestone's changes (documentation only: this report and the README).
Everything below was run and observed on that date unless a section says otherwise.
Design and decisions: [v3-design.md](v3-design.md). V2: [v2-release-report.md](v2-release-report.md).

## 1. V1 and V2 behavior preserved

- Existing monitors keep watching what they watched, with the V1/V2 text rules (now
  named the standard normalization `text-1`, or canonical JSON `json-1`). After the
  upgrade their next check compares with the last V2 version: no new baseline, no
  change reported for upgrading. Shown on a copy of the real V2 database (section 8).
- Old changes keep showing exactly as before (`unified-1`); no historical text or hash
  is rewritten (every old row compared, section 8).
- The V2 API fields keep their meaning (V3 only adds fields); Add monitor is unchanged.
- Unchanged in V3: the fetcher's address and URL rules (`safe_fetcher.py`,
  `address_policy.py`, `url_policy.py`), retries and pacing, backup/restore, the
  Docker set-up. Telegram only gained one line for JSON changes ("Values: …").

## 2. What V3 added, and what was left out

| Milestone | Added |
|---|---|
| V3-0 | Audit of V2, design, decisions (approved) |
| V3-1 | **Comparison pipeline**: settings versions (`comparison_configs`), the compared text kept next to the extracted text, comparison formats, all-or-nothing migrations |
| V3-2 | **Ignore rules**: up to 20 CSS, XPath or JSONPath rules removing parts inside the watched part; per-rule match counts; warnings (no match; everything removed → `all_content_ignored`); limits; time-limited workers |
| V3-3 | **Normalization**: the six standard clean-up steps documented; one option, *ignore letter case* (web pages only); text before and after the clean-up in the preview |
| V3-4 | **Diffs**: summary line, word highlights, JSON structural diff (changed, added and removed paths; array order kept), bounded output |
| V3-5 | **UI and history**: Comparison settings card, Settings history tab, settings version and baseline reason on every check, change diagnostics ("How this change was found") |
| V3-6 | Release verification (this report), README status and "Upgrading" for V2 → V3 |

Deliberately not in V3 (decided in V3-0; optional in the roadmap): notification
thresholds, a manual baseline reset. Also not: rules that remove text nodes or
attributes, regular expressions in rules (JSONPath `match`/`search` stay refused),
normalization options beyond letter case (numbers, dates, punctuation and URLs are
never removed). Still excluded by the roadmap: browsers or JavaScript rendering,
logins, API keys or headers, AI, more users, queues.

## 3. Architecture

Unchanged from V1/V2: browser → Next.js (`/api` proxy) → FastAPI → SQLite.
`services/safe_fetcher.py` is still the only code that contacts monitored websites.

New or changed backend modules: `services/comparison.py` (the pipeline after
extraction), `services/comparison_configs.py` (settings versions),
`services/ignore_rules.py` (validation and removal, in the time-limited worker
process), `services/normalization.py` (`fold_case`), `services/json_diff.py`
(structural diff), `services/history.py` (settings version and baseline reason per
check), `db/migrate.py` (migrations in one transaction).
Frontend: `components/ComparisonSettings.tsx`, `ComparisonForm.tsx`,
`JsonDiffView.tsx`, `lib/settings.ts`, word highlights in `lib/diff.ts`.

## 4. Database migrations and upgrade

Three additive migrations: `0f74da1b5d78` (settings versions: one version 1 per
period of unchanged V2 extraction settings; `config_id` and `comparison_format` on
saved versions), `b2863213b015` (per-rule ignored counts), `5c2e9f1a7d43` (diff
format, structural diff and path counts on changes). They only add tables and
columns; old rows get values that mean "as before". They run automatically at
startup, all or nothing. Upgrade and rollback steps: README "Upgrading" (backup
first; going back means restoring that backup with the older version).

## 5. Commands

As in V1 and V2 (V1 report section 4), plus README "Upgrading". Checks: backend
`uv run ruff check app`, `uv run ruff format --check app`, `uv run mypy app`,
`uv run pytest`; frontend `npm run lint`, `npm run format:check`, `npm run typecheck`,
`npm test`, `npm run build`.

## 6. Tests run and their results

| Check | Result |
|---|---|
| Backend lint, format, types | ruff: all checks passed; 95 files formatted; mypy: no issues in 95 files |
| Backend tests | **1,168 passed** (two full runs today in this milestone, both passed) |
| Of which fetcher / URL / address security tests | 300 passed (unchanged since V2) |
| Mutation checks | Each V3 milestone that changed rules was mutation-checked when it was built (for example V3-4: 40/40 caught, V3-5: 21/21), adding tests for every mutation first missed. No security code changed in V3 |
| Frontend lint, format, types | no errors |
| Frontend tests | **129 passed** (14 files) |
| Frontend production build | succeeded |
| Known vulnerabilities in dependencies | npm audit: 0; pip-audit (44 production Python packages): 0 |
| Fresh install from a clean clone of GitHub `main`, own Compose project | both containers healthy 34 s after `docker compose up -d --build` |
| V3 acceptance script on the fresh install, through the dashboard's `/api` | **25/25 passed**. One step was run a second time: timeapi.io answered HTTP 502 for a few minutes (ChangeJo recorded these as failures, correctly); on the re-run the step passed |
| Real browser (headless Edge) on the fresh install, V3 screens | 10/10 steps passed; no console errors, page errors or server errors |

What the acceptance script did, against public sites: a clock page changed on every
check without rules, then a settings change (two rules) started a baseline
(`new_settings`, version 2) and the next checks were `unchanged`; an XPath rule; a rule
matching nothing (warning, count 0); rules removing everything (preview warning,
check fails `all_content_ignored`, not retried); 8 invalid rules refused with 422
(bad syntax, wrong kind for the mode, regex functions, more than 20 rules); JSON
rules and their counts; a JSON change listing exactly the changed paths
(`$.dateTime`, `$.milliSeconds`, `$.seconds`, not the ignored ones); whole-JSON and
JSONPath diffs (`$.uuid`, `$[0]`); letter case folding, and refused for JSON; settings
versions, baseline reasons, saved versions keeping their settings version; name and
interval edits not creating a version.

The browser walkthrough: the Comparison settings card (collapsed, its summary, the
three sections, the six steps), Edit holding only name, interval and URL, baseline
reasons in the check history, the Settings tab, a change page with word highlights
and diagnostics, a JSON change, a saved version's format, Add monitor unchanged, and
no horizontal overflow at phone width.

## 7. Security controls and evidence

- Every mode with rules and letter case uses the one safe fetcher; rules only change
  what is compared after the fetch.
- Live, from inside Docker on the fresh install: **56/56 previews refused**: the same
  14 internal targets as in V2 (`backend:8000`, `frontend:3000`, `127.0.0.1`,
  `localhost`, `host.docker.internal`, `169.254.169.254`, `10.0.0.1`, `192.168.1.1`,
  `172.17.0.1`, `[::1]`, `[::ffff:127.0.0.1]`, `2130706433`, `0x7f000001`, port 22)
  × 4 variants with ignore rules and letter case (whole page + CSS rule, CSS selection
  + letter case, XPath + XPath rule, whole JSON + JSONPath rule):
  `blocked_destination` 48, `invalid_url` 8.
- A saved internal URL with rules: every check fails as `blocked_destination` and is
  not retried (seen live); nothing is fetched.
- Rules: invalid CSS, XPath extension functions, non-element XPath results and
  JSONPath regex functions are refused; at most 20 rules of at most 1000 characters;
  at most `APP_EXTRACTION_MAX_MATCHES` matches per rule; rules run in worker processes
  with a hard time limit.
- Diffs are bounded (200 listed JSON changes, cut values and paths, the existing
  diff size limits); word highlights have their own limits.
- Fetched text, compared text, JSON values and paths are shown as escaped text,
  never as HTML (frontend tests, as in V1).

## 8. Backup, restore and upgrade verification

**V2 → V3, on a copy of the founder's real V2 database** (2 monitors, 50 check runs,
28 saved versions, 25 changes). The backup was made with the backup command inside
the running ChangeJo (which only reads the data) and is also kept in the git-ignored
`data/docker-backups/`. The test ran in a separate Docker Compose project (own volume,
port and image names, no `.env`, scheduler off) with V2 images built from the last
V2 commit and then V3 images:

1. V2 started; the copy restored with the README's restore commands.
2. Backup inside the container and copy out, as in README "Upgrading".
3. `docker compose up -d --build` with V3: healthy; the log shows the three
   migrations and `Database schema is up to date`; all pages load.
4. Every old row compared with the pre-upgrade backup: **105 rows, all values
   unchanged**. New columns: one settings version 1 per monitor (whole page, no rules,
   no options); saved versions `text-1` with no separate compared text; changes
   `unified-1`. Integrity ok, 0 foreign-key problems.
5. Checks through the dashboard: the active monitor `unchanged` against its last V2
   version (settings version 1, no new baseline). The other monitor is paused in the
   real data (a check is refused, as it should be); resumed in the copy, its check
   compared with its last V2 version. Old baselines are explained (first check,
   URL change); the oldest change still shows its V2 diff.
6. V2 started on the upgraded database: refuses (`Can't locate revision`), keeps
   restarting, changes nothing.
7. Rollback as in the README (restore the pre-upgrade backup with V2): V2 healthy with
   the pre-upgrade data; the checks made under V3 are gone, as documented.
8. Upgrading again: healthy, three migrations, 105/105 rows unchanged.

**V1 → V3 directly, on a copy of the real V1 database** (2 monitors, 40 check runs,
28 saved versions, 25 changes; migrated natively with all five later migrations):
**95 old rows, all unchanged**, integrity ok.

All-or-nothing upgrades (a failing migration leaves the database exactly as it was)
are covered by `test_a_failed_upgrade_changes_nothing`. Backup and restore themselves
are unchanged since V1 and their tests still pass.

## 9. Known limitations and risks

- All V1 and V2 limitations remain (V2 report section 9): **no login**, plain HTTP
  only, manual backups, fixed image names in `compose.yaml`, at most 2 retries.
- Rules see the HTML the server sends, not what JavaScript builds. Rules select whole
  elements or values; they cannot remove one attribute or part of a text.
- A broad rule can hide real changes. Mitigations: counts on every check, warnings,
  "everything removed" fails; but a rule that removes too much yet not everything is
  only visible in its counts.
- Ignore letter case is for web pages only; JSON has no normalization options.
- Word highlights are skipped for very long lines and for line pairs with no word in
  common (the line diff is still shown). JSON diffs over 5,000 array elements are
  marked approximate.
- The live tests depend on public sites (timeanddate.com, timeapi.io, httpbin.org);
  one was briefly down during this run (section 6).
- Not tested live: the Telegram line for JSON changes (the test installs have no
  token; covered by tests); a restart during a V3 check (retry and restart behavior
  are unchanged since V2, where they were tested live).
- Six unnamed Docker volumes from 25 Dec (milestone 9 testing) are still on this PC;
  harmless, left alone.

## 10. V3 acceptance checklist (roadmap "V3 is done when")

| # | Criterion | Status | Evidence |
|---|---|---|---|
| 1 | HTML and JSON ignore rules work and can be previewed | ✅ tested | Acceptance script (CSS, XPath, JSONPath; counts, warnings, refusals); browser |
| 2 | Normalization is conservative, documented, and versioned | ✅ tested | Six steps in README and UI; `text-1`/`json-1`; letter case off by default, a new settings version; tests that numbers, dates, prices, punctuation, URLs and order survive |
| 3 | Meaningful changes remain detectable | ✅ tested | Live: with rules, a real JSON change reported with exactly its paths; tests |
| 4 | HTML/text diffs are readable and bounded | ✅ tested | Summary and word highlights (browser); size limits (tests) |
| 5 | JSON diffs identify changed paths and preserve array order | ✅ tested | Live `$.uuid`, `$[0]`, timeapi.io paths; tests for nested objects, arrays (insertions keep later indexes), large changes |
| 6 | Summaries are deterministic and explainable | ✅ tested | Counts stored with each change; "How this change was found" (browser); no AI |
| 7 | Historical observations remain interpretable by configuration version | ✅ tested | Every saved version has its settings version; Settings tab; V2 history after the upgrade shows version 1 and its baseline reasons |
| 8 | Configuration changes create deliberate baselines, not false change alerts | ✅ tested | Live: settings change → baseline `new_settings`, then `unchanged`; name/interval edits keep the version; upgrade → no baseline |
| 9 | Migrations, tests, security, backup/restore, and upgrade docs are verified | ✅ tested | Sections 6–8; README "Upgrading" rehearsed end to end including rollback |

## 11. Changes in this milestone, and decisions for the founder

Changed: this report; README (status, "Upgrading" for V2 → V3 with the V2 rollback
commit and how it was verified, V3 limitations). No code changed in this milestone.

Decisions that are yours:

- Approve V3 as done.
- Upgrade your own ChangeJo (still V2 in Docker) following README "Upgrading",
  starting with a fresh backup. Your monitors keep working without changes; one of
  them is paused in your data (it was before, too).
- Optional, later: notification thresholds or a manual baseline reset (deferred in
  V3-0).
