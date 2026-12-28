# ChangeJo V2 — audit and design (V2 milestone 0)

Status: **proposal, waiting for founder approval.** No code has been changed for V2.
Date: 27 Dec 2026. Audited code: commit `78b95e4` (same application code as the
verified V1 release `4b78d16`, see [v1-release-report.md](v1-release-report.md)).

V2 goal (from the founder's roadmap): monitor a selected part of an HTML page (CSS
selector or XPath) or a public JSON endpoint (whole or JSONPath), with preview and
validation; retry temporary failures; use conditional requests (ETag/Last-Modified);
clearer diagnostics. Existing monitors must keep working exactly as before.

## 1. Audit results

Checks re-run on 27 Dec 2026: backend ruff, format, mypy (65 files) and **488 tests
passed**; frontend lint, format, typecheck, **55 tests passed**, production build OK.

How a V1 check works today (`app/services/checks.py`): start (short write
transaction, CheckRun `running`) → fetch with `SafeFetcher` (no transaction open) →
`process_html` (extract → normalize → truncate → SHA-256) → compare with the latest
observation of the same `url_revision` and `extractor_version` → save run,
observation, change event and next check time in one transaction.

### Capability matrix (V2 requirements against V1)

| V2 requirement | Status in V1 | Where / evidence |
|---|---|---|
| Full-page HTML as default | ✅ implemented and verified | `extraction.py`, `content.py`; M10 acceptance |
| Same pipeline for preview and checks | ✅ | `process_html` used by `preview.py` and `checks.py` |
| New baseline when what is compared changes | ✅ for URL edits (`url_revision`) and extractor changes (`extractor_version`) | `monitors.update_monitor`, `checks._comparable` |
| CSS selector extraction | ❌ missing (library present: `soupsieve` via BeautifulSoup) | — |
| XPath extraction | ❌ missing (library present: `lxml`) | — |
| JSON monitoring | ❌ missing; the fetcher **refuses** non-HTML | `safe_fetcher.py:372` (`HTML_CONTENT_TYPES`) |
| JSONPath | ❌ missing (no library) | — |
| Preview with warnings | ✅ for full page | `preview.py` (empty, JavaScript, little text, truncated) |
| Failure categories | ✅ mostly: `invalid_url`, `blocked_destination`, `dns_error`, `dns_timeout`, `connect_error`, `tls_error`, `timeout`, `too_many_redirects`, `invalid_redirect`, `http_error` (+status), `unsupported_content_type`, `response_too_large`, `unsupported_encoding`, `bad_response`, `internal_error`, `url_changed`, `interrupted` | `safe_fetcher.py`, `checks.py` |
| Diagnostics: last attempt/success, HTTP status, duration, error | ✅ | `CheckRun`, monitor page "Check history" |
| Retry of temporary failures | ❌ failures wait for the next normal interval | `checks.py` module docstring |
| Retry-After | ❌ for websites (exists only for Telegram) | `notifications.py` |
| ETag / Last-Modified / 304 | ❌ never sent; a 304 would currently be an `http_error` | `safe_fetcher._read_response` |
| Per-host pacing | ❌ only a global concurrency limit | `SafeFetcher._semaphore` |
| Persisted schedule, restart recovery, coalescing, no overlap, bounded due query, stale-run recovery, pause | ✅ implemented and verified (M6, M10) | `scheduler.py`, `checks.recover_interrupted_runs` |
| SSRF protection | ✅ mutation-checked tests, verified live in Docker | `safe_fetcher.py`, `test_safe_fetcher.py` |
| Migrations at startup, backup/restore | ✅ | `db/migrate.py`, `db/backup.py` |

Nothing in V2 was implemented in V1, so there is nothing to duplicate.

### Measured risk: expensive expressions

On a 0.8 MB test page (40,000 elements) the XPath `//p[count(preceding::p) < 3]` took
**10.3 s**; the same page with `//p` took 19 ms, and CSS selectors took 120–160 ms.
Such costs grow roughly with the square of the page size, so at the 5 MB limit one
expression can take minutes. XPath runs inside lxml's C code: a thread cannot be
interrupted, so an `asyncio` timeout would not stop it (it would keep a check slot
busy and delay shutdown). **Custom extraction therefore needs a hard time limit in a
separate process** (section 3.4).

## 2. Design principles applied

- Additive migrations with V1-equivalent defaults; no column renamed or removed.
- One network boundary: JSON and conditional requests are options of the existing
  `SafeFetcher`, not a second fetcher.
- Reuse V1 mechanisms instead of adding parallel ones: `url_revision` for new
  baselines, `extractor_version` for format versions, `next_check_at` for retries.
- No silent fallback: an expression that matches nothing is an error, never "the
  whole page".

## 3. Proposed design

### 3.1 Extraction modes

Stored on the monitor as `extraction_mode` plus a nullable `extraction_expression`:

| Mode | Expression | Output compared |
|---|---|---|
| `html_full_page` (default) | none | V1 text, unchanged |
| `html_css_selector` | CSS selector | text of matched elements, in document order |
| `html_xpath` | XPath 1.0 | text of matched nodes/values, in document order |
| `json_full` | none | canonical JSON (below) |
| `json_path` | JSONPath (RFC 9535) | canonical JSON of the selected values |

The source (`html`/`json`) follows from the mode, so it is not stored separately.

- **CSS** (soupsieve, on the BeautifulSoup tree V1 already builds): each matched
  element is rendered with the **existing** V1 text renderer (same hidden/script
  rules, same layout), separated by a blank line. Nested matches (a match inside
  another match) are rendered once, as part of the outer one.
- **XPath** (lxml): elements are rendered with the same renderer; text nodes and
  attribute values as their text; `string`/`number`/`boolean` results (e.g.
  `count(//li)`) as one canonical value. No namespaces or extension functions are
  registered, so expressions cannot call anything beyond XPath 1.0.
- **JSON**: parsed with Python's standard `json` module; `NaN`/`Infinity` rejected;
  duplicate keys rejected (ambiguous); depth and node count bounded. Canonical form:
  object keys sorted, arrays kept in order, numbers and types preserved,
  pretty-printed with 2-space indentation and non-ASCII kept as UTF-8 (so V1's
  line diff stays readable until V3's structured JSON diff). Rendered as escaped text.
- **JSONPath**: library `jsonpath-rfc9535` (strict RFC 9535, the 2024 standard; same
  author as `python-jsonpath`; requires Python ≥ 3.12). Result order as defined by
  the RFC. The regex functions `match()` and `search()` are **disabled** in V2 (the
  roadmap excludes regex until a separate review); filters such as
  `$.items[?@.price < 10]` work. Tried on 27 Dec 2026 with version 2.2.0: removing
  the two functions from the environment makes such expressions fail with "unknown
  function"; syntax errors report the position; the library also limits recursion
  and expression depth.

Results that match nothing:
- Preview: shown as "0 matches" with an explanation; saving is still allowed (the
  part may appear later), with a warning.
- Check: a **failed** run with code `no_matches`; the previous observation is kept.
  (Treating it as empty text would report "everything was removed" whenever a site
  is redesigned.)

Invalid expressions are refused when saving (HTTP 422, code `invalid_expression`,
with the parser's position/reason in plain words).

Limits (new settings with conservative defaults): expression length 1,000 chars;
at most 1,000 matched nodes/values; JSON depth 64 and 100,000 nodes; the existing
500,000-character text limit for output.

### 3.2 New baselines and history

- Changing `extraction_mode` or `extraction_expression` works exactly like a URL
  change today: `url_revision` is incremented (its meaning widens to "what is being
  compared"; the name is kept for API compatibility), status becomes `pending`, a
  check runs right away, and the next success is a baseline, not a change.
- Each new observation stores a snapshot: `extraction_mode`, `extraction_expression`,
  `match_count`. Old observations get `html_full_page` and no expression, which is
  exactly how they were made.
- `extractor_version` gets a value per mode (e.g. `"1"` stays full-page V1,
  `"css-1"`, `"xpath-1"`, `"json-1"`), so changing the rules of one mode later only
  re-baselines monitors of that mode.

### 3.3 Fetcher changes (`safe_fetcher.py`)

The validation steps stay where they are; only the response handling gets options:

- `fetch(url, *, accept="html" | "json", validators=None)`. `accept` sets the
  `Accept` header and the allowed content types: HTML as today; JSON =
  `application/json` and `application/*+json`. Missing `Content-Type` stays allowed,
  as in V1 (the parser then decides).
- **304 Not Modified** becomes a successful result marked `not_modified` (only if
  validators were sent; otherwise still `http_error`).
- `FetchError` gains `retry_after_seconds` (parsed from `Retry-After` on 429/503,
  both seconds and HTTP-date forms, clamped).
- **Per-host pacing**: at most one request per host at a time and at least
  `APP_FETCH_HOST_SPACING_SECONDS` (default 2 s) between requests to the same host,
  in memory (one backend process, as in V1).
- Every new behavior gets tests, and the fetcher's mutation check is repeated.

### 3.4 Time-limited extraction

CSS, XPath and JSONPath extraction run in a small pool of worker processes
(`concurrent.futures`, size = `max_concurrent_checks`). Each job has a hard time
limit (default 10 s, `APP_EXTRACTION_TIMEOUT_SECONDS`); on timeout the worker is
terminated and replaced, and the check fails with `extraction_timeout`. Full-page
extraction keeps running as today (linear time, already bounded). To be verified in
Docker (read-only filesystem; Python's process pool needs `/dev/shm`, which Docker
provides).

### 3.5 Retries

Smallest design that meets the roadmap, reusing the persisted schedule:

- Temporary failures: `dns_timeout`, `connect_error`, `timeout`, `bad_response`, HTTP
  429, 500, 502, 503, 504. (`interrupted` needs nothing new: V1 already keeps the
  monitor due, so it is checked again right away.) Everything else (blocked, invalid, TLS, 4xx,
  invalid JSON, `no_matches`, `extraction_timeout`, …) is permanent: no retry.
- After a temporary failure, `next_check_at` is set to the retry time (instead of
  the normal interval) and `Monitor.retry_attempt` is incremented. At most 2 retries
  (3 attempts per scheduled check), backoff about 1 and 5 minutes with ±20 % jitter.
  `Retry-After` is honored up to 1 hour. A retry is never scheduled later than the
  normal next check would have been; then the normal check simply happens.
- Success or a permanent failure resets `retry_attempt` to 0.
- Survives restarts automatically (it is just `next_check_at` and a counter); pause
  clears it; retries go through the same scheduler, concurrency limit and per-host
  pacing. Jitter spreads retries when many monitors fail at once.
- `CheckRun.attempt` (1, 2, 3) links attempts to one scheduled check. Only a
  successful attempt can create an observation or a change, so a retry can never
  produce a duplicate change.

### 3.6 Conditional requests

- Stored on the monitor after each successful check: `http_etag`,
  `http_last_modified` and `http_validators_url` (the final URL that sent them).
- Sent only when **all** hold: the request goes to exactly that URL (so validators
  never travel to another origin after redirects), the monitor's `url_revision` and
  the current `extractor_version` match the latest observation (otherwise a full
  response is needed for a new baseline), and that observation exists.
- A 304 is recorded as an `unchanged` run with `not_modified = true`, without a new
  observation. Validators are cleared whenever the URL or extraction settings change.
- Servers that ignore validators just send 200 as before. A changed ETag with the
  same content is `unchanged` (comparison is still by content hash).

### 3.7 Database changes (Alembic, additive)

| Table | New columns (defaults give V1 behavior) | Milestone |
|---|---|---|
| `monitors` | `extraction_mode` (`html_full_page`), `extraction_expression` (NULL) | V2-1 |
| `observations` | `extraction_mode` (`html_full_page`), `extraction_expression` (NULL), `match_count` (NULL) | V2-1 |
| `monitors` | `retry_attempt` (0), `http_etag`, `http_last_modified`, `http_validators_url` (NULL) | V2-4 |
| `check_runs` | `attempt` (1), `not_modified` (false), `retry_after_seconds` (NULL), `retry_at` (NULL) | V2-4 |

No changes to `change_events`. Migrations are tested on a copy of the founder's real
V1 database (taken with the backup tool) before the real one is upgraded.

**Rollback limits:** V1 cannot open a V2 database: the backup tool refuses newer
schema versions, and startup fails with "Can't locate revision" (tested). Going back to V1 means restoring the backup
made before the upgrade, losing checks made since. The upgrade instructions will say
so and start with a backup.

### 3.8 API changes (all backwards compatible)

- `POST /monitors`, `PATCH /monitors/{id}`: optional `extraction_mode` (default
  `html_full_page`) and `extraction_expression` (required for selector/path modes,
  refused for full modes).
- `POST /monitors/preview`: optional mode and expression; response adds
  `extraction_mode`, `extraction_expression`, `match_count`, and for JSON the
  canonical text. Output stays bounded as today.
- Monitor, observation and check-run responses gain the new fields. Existing
  fields keep their meaning, so the V1 frontend would keep working.

### 3.9 Frontend

- Add monitor: a "What to watch" choice under the URL: **Whole page** (default, as
  today) · Part of the page (CSS selector) · Part of the page (XPath) · Whole JSON ·
  JSON values (JSONPath). The expression field appears only when needed, with 2–3
  examples and a note that selectors see the server's HTML, not what JavaScript
  builds. Preview shows the match count, invalid-expression and no-match states.
- Monitor page: shows what is watched; editing it uses the same confirmation as
  "Change URL" (new baseline).
- Check history: attempt number, "retry scheduled at …", "not modified (304)", and
  the failure category in plain words.
- Fetched text and JSON stay escaped text, never HTML.

## 4. Milestones (as in the roadmap, with the decisions above)

| # | Content | Ends with |
|---|---|---|
| V2-1 | Extraction foundation: modes, columns, migration, V1 behavior unchanged, migration test on a copy of the real database | Old monitors identical, tests |
| V2-2 | CSS and XPath: extraction, validation, no-match, time-limited workers, preview API + UI | Usable for HTML sections |
| V2-3 | JSON: fetcher JSON option, canonical JSON, JSONPath, preview UI | Usable for public JSON |
| V2-4 | Reliability: retries, Retry-After, per-host pacing, ETag/304, diagnostics UI | Restart/concurrency tests |
| V2-5 | Upgrade verification: real-database migration, Docker upgrade, full test/security suite, acceptance checklist, report | V2 done; V3 waits for approval |

Each milestone: explain concepts first, tests, mutation check where security code
changes, all checks, one commit, stop for approval.

## 5. Risks

| Risk | Mitigation |
|---|---|
| Expensive XPath/CSS/JSONPath (measured: 10 s on 0.8 MB) | Worker processes with a hard time limit (3.4), result limits |
| Changing the security-critical fetcher | Validation code untouched; new options tested; mutation check repeated |
| Worker processes in the read-only Docker container | Verified in V2-2 before relying on it |
| Retries hammering a struggling site | Max 2 retries, backoff + jitter, Retry-After, per-host pacing |
| 304 hiding a needed full fetch | Validators only for the same URL, revision and extractor version |
| Migration of real data | Additive only; tested on a copy of the real database; backup first |
| JSONPath dialects differ | One strict RFC 9535 library, pinned; its syntax tested and documented |
| Sites that need JavaScript | Still out of scope; the preview warnings stay |

## 6. Decisions for the founder

Recommended options are listed first; the design above assumes them.

1. **Nothing matches at check time** → failed check `no_matches`, old text kept.
   (Alternative: treat as empty content and report a change.)
2. **Retries** → up to 2 retries after about 1 and 5 minutes. They may happen sooner
   than the minimum interval, because they belong to the same scheduled check.
3. **XPath results** → elements, text, attributes and single values like `count()`.
   (Alternative: elements and text only.)
4. **JSONPath** → `jsonpath-rfc9535`, strict standard, regex functions off.
5. **Time limit** → separate worker processes, 10 s per extraction.
6. **Per-host pacing** → 2 s between requests to the same website.
