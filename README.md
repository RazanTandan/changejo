# ChangeJo

A small, single-user, self-hosted tool that monitors public webpages for meaningful
text changes and shows what changed.

> **Status:** V1 complete (Milestones 1–10): monitor API, safe page fetcher, text
> extraction/normalization/diff with preview, checks with saved history, automatic
> scheduled checks with restart recovery, the web dashboard, optional Telegram
> notifications, backup/restore, and Docker Compose deployment. Verified both natively
> and with Docker Compose; the final release check (fresh install, acceptance
> checklist, security) is in [docs/v1-release-report.md](docs/v1-release-report.md).
>
> **V2 complete** (Milestones 0–5; design: [docs/v2-design.md](docs/v2-design.md),
> release check: [docs/v2-release-report.md](docs/v2-release-report.md)). A monitor can
> watch the whole page (the default, as in V1) or only part of it, chosen with a CSS
> selector or an XPath expression; or a JSON API, whole or with JSONPath. Temporary
> failures are retried, websites are asked politely (pacing, `Retry-After`, "not
> modified" responses), and the check history explains every failure. Coming from V1?
> See [Upgrading](#upgrading).
>
> **V3 complete** (Milestones 0–6; design: [docs/v3-design.md](docs/v3-design.md),
> release check: [docs/v3-release-report.md](docs/v3-release-report.md)). Ignore rules
> (CSS, XPath, JSONPath) remove noise such as clocks and counters before comparing;
> an optional "ignore letter case"; every settings change is a numbered settings
> version that starts a deliberate baseline; changes show a summary, word highlights
> and, for JSON, the changed paths. Coming from V2? See [Upgrading](#upgrading).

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

Either of:

- **Docker Desktop** (recommended for everyday use): see [Run with Docker](#run-with-docker).
- **Python 3.14 and uv, plus Node.js 24+ and npm**: for development, see
  [Run locally](#run-locally-development).

## Run with Docker

```
Browser ──> 127.0.0.1:3000 ──> [frontend container] ──(private network)──> [backend container] ──> volume "changejo-data"
```

Start Docker Desktop, then from the project folder:

```bash
cp .env.example .env          # optional: settings such as Telegram (see below)
docker compose up -d --build  # build the images and start (first time: a few minutes)
docker compose ps             # both should say "(healthy)" after a few seconds
```

Open http://127.0.0.1:3000.

| Task | Command |
|------|---------|
| Status and health | `docker compose ps` |
| Follow the logs (Ctrl+C stops following, not the app) | `docker compose logs -f` |
| Stop (containers are removed; **data is kept**) | `docker compose down` |
| Start again | `docker compose up -d` |
| Update after changing the code or pulling a new version | `docker compose up -d --build` |
| Apply changes to `.env` | `docker compose up -d` (it recreates the backend with the new settings; `docker compose restart` does **not** re-read `.env`) |

Never run `docker compose down -v`: `-v` deletes the data volume, i.e. all monitors
and history.

How it is set up (`compose.yaml`, `backend/Dockerfile`, `frontend/Dockerfile`):

- **Only the dashboard is reachable, and only from this computer**: the frontend is
  published on `127.0.0.1:3000`. The backend has no published port at all; only the
  frontend can reach it, over a private network Docker creates. To use another port,
  set `CHANGEJO_PORT=3001` in `.env` (and `APP_PUBLIC_BASE_URL` to match).
- **Data** lives in the Docker volume `changejo-data` (the database at `/data/monitor.db`
  inside the backend container). It survives restarts, rebuilds and
  `docker compose down`.
- **Settings and secrets** are read from `.env` when the containers start and are
  never copied into an image. Storage location, network address and production mode
  are fixed by `compose.yaml` and override the same names in `.env`.
- **Health checks**: Docker asks each container regularly whether it is OK (the
  backend's check includes the database). The frontend starts only once the backend
  is healthy.
- **Restart policy** `unless-stopped`: if a container crashes it is restarted, and
  both start again when Docker Desktop starts, unless you stopped them yourself
  (`docker compose down` or `stop`). Docker Desktop itself starts with Windows only if
  you enabled that in its settings.
- **Hardening**: both containers run as an ordinary user (not root), with read-only
  system files (only the database folder and Next.js's cache are writable) and no
  extra Linux privileges. Images contain only what is needed to run (no source code
  for the frontend, no tests, no build tools) and use pinned versions (Python 3.14.4,
  Node 24.12.0, uv 0.12.3).
- **Shutdown**: `docker compose down`/`stop` gives running checks time to finish (the
  backend stops cleanly within seconds; Docker waits up to 30 s before forcing it).
- **Inside Docker the safe fetcher still refuses internal addresses**: the container
  names (`backend`, `frontend`), `host.docker.internal` (your computer), Docker's
  gateway and DNS addresses are all blocked like any other private address.

The Docker version and a locally run ChangeJo (below) have **separate databases**.
Don't run both at the same time: they would both use port 3000, and with the same
monitors and Telegram settings you would get every alert twice. To move your data
into Docker, make a backup with the local version and restore it into Docker (see
[Backup and restore](#backup-and-restore)).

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

## Using the dashboard

- **Monitors** (home): every monitor with its status, last/next check, and interval.
  Refreshes every 15 seconds.
- **Add monitor**: enter a URL and press **Preview** to see exactly the text that will
  be tracked. Then choose a name and how often to check, and **Save**. The first check
  runs right away and becomes the baseline (no change is reported for it). The
  dashboard does not let you save an invalid or blocked URL (for example a private
  network address); the API accepts any well-formed URL, but every check of a blocked
  one fails as blocked, without contacting it. If the site
  itself fails (timeout, error page, not HTML), you can still save it; failed checks
  are shown in its history (with the kind of problem in plain words), and temporary
  failures are retried a few minutes later (see "Retries" below).
- **Monitor page**: **Check now**, **Pause**/**Resume**, **Edit** (name, interval,
  and **Change URL**, which starts a new baseline), and **Delete** (asks for
  confirmation; removes all history). The **Comparison settings** card (collapsed until
  you open it) holds everything that decides which text is compared: *What is
  watched*, *Ignore rules*, and *Normalization* (the standard clean-up explained, and
  the letter case option); see "Settings versions" below. Tabs show detected
  **Changes**, the **Check history** (including errors, and for each baseline why it
  was one), **Saved versions** of the page text, and the **Settings** versions.
- **Settings**: whether Telegram notifications are set up, and a button to send a
  test message (see [Telegram notifications](#telegram-notifications-optional)).
- **Change page**: a summary line, what changed (see "Reading a change"), links to
  both saved versions, and under **How this change was found**: what was watched,
  the settings version, how the text was compared, what each ignore rule removed
  (now and before), the letter case option, and whether the diff was cut off.

Page text from monitored sites is always displayed as plain text, never as HTML.

## Telegram notifications (optional)

When a monitored page **changes**, ChangeJo can send you a Telegram message with
the monitor's name, its URL, when the change was detected, how many lines
changed (for JSON monitors also "Values: 2 changed, 1 added, 0 removed"), and
(optionally) a link to the change page. Page text is never sent.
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
returns the text a monitor would track (nothing is saved). With `extraction_mode`,
`extraction_expression`, `ignore_rules` and `ignore_case` it also shows what each rule
removes and the text that would be compared (`comparison_text`, null when it is the
same), and the text before normalization (`raw_text`, null when the same). Try it in the interactive
API docs: http://127.0.0.1:3000/api/docs (development mode).

## How page text is extracted

- Removed: `<head>` (the `<title>` is returned separately), scripts, styles, `noscript`,
  `template`, SVG, iframes, embedded objects, comments, and elements hidden with the
  `hidden` attribute or an inline `display:none` / `visibility:hidden` style.
- Kept on purpose: navigation, headers, footers, tables, and lists. Guessing which parts
  "matter" could hide real changes; the trade-off is that menu changes count as changes.
- Block elements (paragraphs, list items, headings, table rows) become lines; inline
  elements (links, bold text) stay within their line; table cells are joined with ` | `.
- Normalization only removes formatting noise. Words, numbers, dates, prices,
  punctuation, URLs and line order are never changed (the tests check this). These
  rules are the **standard normalization, version `text-1`**, applied in this order:
  1. Line endings (`\r\n`, `\r`) become `\n`.
  2. Invisible characters are removed: zero-width space, word joiner, byte-order mark,
     soft hyphen, and control characters other than newline and tab.
  3. Unicode spaces (non-breaking space, thin space, …) and tabs become a normal
     space; Unicode line and paragraph separators become `\n`.
  4. Unicode NFC: an `e` followed by a combining accent and a ready-made `é` become
     the same character. (This runs after step 2, because removing an invisible
     character can bring a letter and its accent together.)
  5. Runs of spaces become one space, and each line is trimmed.
  6. At most one blank line in a row; blank lines at the start and end are removed.

  Normalizing twice gives the same result. The rules never change in place (new
  rules would be a new version, and texts of different versions are never compared).
  For a CSS/XPath selection each match is normalized on its own, then the matches are
  joined with a blank line. JSON is not normalized this way: it is written as
  canonical JSON (see "Watching a JSON API").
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

## Watching part of a page (CSS selector or XPath)

"What to watch" (when adding a monitor, or under **Comparison settings** on its page) can be the
**whole page** (default) or only part of it. Only that part is compared, so a changing
banner or "last updated" line elsewhere no longer counts as a change.

| Mode | Examples | Result |
|---|---|---|
| CSS selector | `#price`, `.release-notes`, `main h2, main p` | text of each matching element |
| XPath 1.0 | `//main//h2`, `//*[@id='price']`, `//meta[@name='version']/@content`, `count(//li)` | text of elements, text nodes and attribute values; or one value such as a count |

- Matches are listed in page order, separated by a blank line. Each element is turned
  into text by the same rules as the whole page (scripts, styles and hidden elements are
  left out; an element inside another match is not repeated).
- Selectors see the HTML the server sends (the browser's "View page source"), not the
  page after JavaScript has run (what the browser's inspector shows). The preview shows
  the match count and the text before you save.
- **Nothing matches** at a check: the check **fails** with `no_matches` and the last
  saved text is kept (a redesigned page must not look like "everything was removed").
  ChangeJo never falls back to the whole page. The preview shows "0 matches" with an
  explanation; saving is still allowed.
- Invalid expressions are refused when saving (`invalid_expression`, with the reason).
  XPath is limited to the standard XPath 1.0 functions: no variables, namespace
  prefixes, regular expressions or extension functions.
- Limits: at most `APP_EXTRACTION_MAX_MATCHES` matches (default 1,000; more fails with
  `too_many_matches`), and each extraction runs in a separate worker process that is
  stopped after `APP_EXTRACTION_TIMEOUT_SECONDS` (default 10; `extraction_timeout`),
  because some expressions can take minutes on large pages. Starting a worker adds about
  a second to each check of such a monitor.
- Changing what is watched starts a new baseline, like changing the URL.

## Watching a JSON API

For URLs that return JSON (for example a release or status API), choose **Whole JSON**
or **JSON values (JSONPath)**. The same safe fetcher is used, with every check above;
it asks for JSON and accepts only `application/json` and `application/…+json`
responses (such as `application/ld+json`). An HTML page for a JSON monitor, or JSON
for a page monitor, fails with `unsupported_content_type` and says which mode fits.

- **Whole JSON** compares the response as data, written in a canonical form: object
  keys sorted, two-space indentation, arrays kept in their order. Key order and
  spacing never count as a change; a value or its type does (`1`, `"1"`, `1.0` and
  `true` all differ). Integers are exact at any size. Non-ASCII text stays readable;
  invisible line-breaking characters (U+2028, U+2029, C1 controls) are shown as
  `\uXXXX` escapes.
- **JSONPath** ([RFC 9535](https://www.rfc-editor.org/rfc/rfc9535)) compares only the
  selected values, each written as canonical JSON and separated by a blank line.
  Examples: `$.version`, `$.releases[0].tag_name`, `$.items[*].price`,
  `$.items[?@.price < 10].name`, `$..price`. The functions `length()`, `count()` and
  `value()` work; the regular-expression functions `match()` and `search()` are not
  supported. Values of an object (`$.*`, `$..x`) come in key order. Nothing matching
  works as for selectors: the check fails with `no_matches` and the last text is kept.
- Refused as `invalid_json`, with the reason (and line/column for syntax errors):
  invalid JSON or text that is not UTF-8; `NaN`/`Infinity` and numbers too large for a
  double; an object with the same key twice (ambiguous); nesting deeper than 64 levels;
  more than 100,000 values. The last saved text is kept.
- JSONPath runs in the same time-limited worker as selectors, with the same match limit.
- Only public JSON without login: ChangeJo sends no API keys, tokens or custom headers.

## Ignore rules

Some parts of a page change at every visit without meaning anything: a timestamp, a
visitor counter, an ad. **Ignore rules** leave them out of the comparison. They are
edited under **Comparison settings → Ignore rules** on a monitor's page (or sent
as `ignore_rules` when creating or editing a monitor through the API).

| Watching | Rule kinds | Examples |
|---|---|---|
| Whole page, CSS selector, XPath | CSS selector, XPath 1.0 (must select elements) | `.timestamp`, `#visitor-count`, `aside, .ad`, `//span[@class='date']` |
| Whole JSON, JSONPath | JSONPath | `$.updated_at`, `$..request_id`, `$.items[*].views` |

- **Select first, then ignore inside.** A rule only removes elements (or JSON values)
  *inside* what is watched; a match elsewhere does nothing. An HTML rule removes the
  whole element with everything in it. A JSON rule removes the value and keeps the
  rest of its object or array; a rule matching a watched value itself removes it.
- **The saved text is kept in full.** Each check saves the extracted text as before,
  plus the *compared text* without the ignored parts; only the compared text decides
  "changed" and appears in diffs. A saved version's page shows both, and how many
  elements or values each rule removed at that check.
- **A broad rule can hide real changes**, so rules are never added automatically,
  every check records what each rule removed, and the preview (**Preview with these
  settings**) shows the text that will be compared before you save. It warns when a rule
  removes nothing (fine if what it is for comes and goes) and when the rules remove
  everything.
- **Rules removing everything** at a check: the check **fails** with
  `all_content_ignored` and the last saved text is kept (an empty compared text would
  hide every later change).
- Validated when saving: at most 20 rules per monitor, each at most 1,000 characters,
  no duplicates, valid syntax, and a kind that suits what is watched (CSS/XPath for
  pages, JSONPath for JSON). To switch a monitor between page and JSON monitoring,
  remove its rules first (or replace them in the same API request). A rule may match at
  most `APP_EXTRACTION_MAX_MATCHES` parts (`too_many_matches`), and rules always run in
  the time-limited extraction worker, even for the whole page.
- Mixing CSS rules with an XPath selection (or XPath rules with the whole page or a
  CSS selection) works on ordinary HTML. On the rare page that the two read
  differently, the check fails with `extraction_failed` and says which kind to use.
- Changing the rules creates a new settings version and **starts a new baseline**
  (text compared under other rules is never compared with the new text).

## Ignore letter case

Under **Comparison settings → Normalization**, web page monitors (whole page, CSS selector, XPath)
have one comparison option, **Ignore letter case**, off by default. With it on,
"Sold out" and "SOLD OUT" count as the same, so a change of letter case alone is
never reported.

- It applies after the ignore rules, to the compared text only: the saved text keeps
  its letters as they were. The compared text, and so the diffs, are in lower case,
  and the change page says so.
- It uses Unicode case folding (`str.casefold`), which is a little stronger than
  lower-casing: "Straße" and "STRASSE" are the same too. Digits, punctuation, spaces
  and line breaks are not touched, so numbers, dates, prices and line order still count.
- JSON monitors don't have it: JSON values are data and are always compared exactly.
  To switch a monitor from a web page to JSON, turn the option off first (or in the
  same API request).
- Turning it on or off creates a new settings version and starts a new baseline.
- API: `ignore_case` (true/false) when creating, editing or previewing a monitor.

**Preview stages.** The preview (on Add monitor, and **Preview with these settings**
under Edit) shows each stage that differs: the text *before* the standard clean-up
(for JSON: the response as received), the text that will be monitored (after it), and
the text that will be compared (without what the ignore rules remove, in lower case if
chosen), with each rule's count.

## Reading a change

Each change page starts with a **summary line**, for example
"3 lines added, 1 removed · 2 parts ignored by rules" (and "diff cut off" when the diff
was too large to keep in full). Everything on it is counted, nothing is guessed.

- **Line by line**: the diff of the compared text, as before. Inside a removed line
  that is directly followed by an added line, the **words that differ are
  highlighted** (with a stronger background and an underline). This is worked out in
  the browser from the stored diff; lines over 2,000 characters or 400 words, and
  pairs with no word in common, are shown without highlights.
- **What changed in the data** (JSON monitors): a structural comparison of the two
  JSON values, listed by path: **Changed** (old → new value), **Added** and
  **Removed**. It compares keys and values, not what they mean.
  - Paths: `$.price`, `$.items[2].name`; keys that are not plain names are quoted:
    `$['odd key']`. For a JSONPath monitor the selected values are compared as a list,
    so `$[0]` is the first selected value.
  - Objects: keys are compared by name, in any order. `null` is a value: a key that
    becomes `null` is *changed*, a key that disappears is *removed*. `1` and `1.0`,
    or `1` and `"1"`, are different values.
  - Arrays keep their order and no IDs are assumed. Unchanged items are matched like
    lines in a diff, so inserting one item reports one addition, not a change of every
    later item. A run of replaced items of the same length is compared item by item;
    otherwise the old items are removed and the new ones added. Removed items are
    numbered as in the previous version, added and changed ones as in the current one.
  - Bounds: at most 200 changes are listed (then "and N more", the counts include
    them all), values are cut at 200 characters and paths at 300. Arrays longer than
    5,000 items are not matched item by item: their changed part is shown as removed
    and added (the page says so).
  - When the compared JSON was cut at the size limit (so it is no longer valid JSON),
    the change has only the line-by-line diff.
- Changes saved before this version show exactly as before (line by line only).

API: `GET /api/changes/{id}` and the change lists have `diff_format` (`unified-1`, or
`json-1` with a structural diff) and `paths_changed`, `paths_added`, `paths_removed`
(null for `unified-1`); the change detail also has `json_diff`:
`{"changes": [{"op": "changed", "path": "$.price", "old": "10", "new": "12"}, …],
"truncated": false, "approximate": false}` (values as compact JSON text; `old` is
null for an addition, `new` for a removal).

## Settings versions

Everything that decides which text is compared (what is watched, the ignore rules,
the letter case option) is one **settings version** of the monitor: version 1 when it
is created, then 2, 3, … each time you save a change under **Comparison settings**.
Versions never change afterwards, and every saved text records the version that made
it, so old history stays readable exactly as it was. Name, interval and URL edits keep
the version.

- Texts are only compared with texts of the same version: the first check after a
  change saves a **new baseline**, and no change is reported for it (you changed
  the settings, the page didn't necessarily change).
- The **Settings** tab lists every version, newest first: what it watched, its rules,
  the letter case option, since when, and how many saved versions it made.
- The **Check history** says why each baseline is one: *first check*, *new URL*, *new
  settings (version N)*, or *an update of ChangeJo changed how the text is made*.
  This is worked out from the saved version just before it (a check only ever
  compares with the newest saved version of the same URL and settings), so it is
  exact also for history saved before V3.
- Saved versions and checks show their settings version (`settings v2`).

API: `GET /api/monitors/{id}/settings-versions` (newest first; `limit` 1–200,
`offset`) returns `version`, `created_at`, `extraction_mode`, `extraction_expression`,
`ignore_rules`, `ignore_case` and `saved_versions`. Check runs have `settings_version`
(null without a text) and `baseline_reason` (`first_check`, `new_url`, `new_settings`,
`new_text_rules`, or null).

There is no manual "reset baseline" button: a check always compares with the newest
saved version, so a reset would change nothing; changing the settings already starts a
new baseline.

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
  (gzip/deflate is decompressed with a hard cap). Only HTML responses are accepted
  (JSON for JSON monitors).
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
   or deletes saved text. So is a selector that matches nothing (`no_matches`), and
   ignore rules that remove everything (`all_content_ignored`).
4. The next check is due one interval after this check started; after a temporary
   failure, a retry comes first (see "Retries").

Rules:

- One check per monitor at a time (a second request gets `409 check_in_progress`).
  Paused monitors are not checked (`409 monitor_paused`).
- Editing the URL, the extraction settings (`extraction_mode`,
  `extraction_expression`), the ignore rules or "ignore letter case" starts a new
  baseline: text read in a
  different way is never compared. If any of them is edited *during* a check, that
  check's result is discarded (`url_changed`). Each saved text records the settings it was read with. Deleting a monitor during a check saves
  nothing.
- If the extraction rules change in a new version, the next check starts a new baseline
  rather than reporting a change that is not on the page.
- Settings versions (V3): every monitor keeps a numbered history of its comparison
  settings (version 1 when it is created, the next one at each edit of the extraction
  settings, the ignore rules or the comparison options; URL, name and interval edits
  keep the version). Each saved text records its settings
  version and its comparison format (`text-1` for HTML, `json-1` for JSON), and only
  texts with the same ones are compared. A saved text can also record a *compared text*
  that differs from the extracted one (`comparison_text`; null means the extracted text
  itself was compared, which is the case for everything saved before V3).
- Checks interrupted by a crash are marked failed (`interrupted`) at the next startup.

History: `GET /api/monitors/{id}/checks`, `/observations`, `/changes` (newest first;
`limit` 1–200, `offset`), `GET /api/observations/{id}` (full saved text), and
`GET /api/changes/{id}` (diff, structural JSON diff if any, plus previous and current
text; see "Reading a change").

## Scheduling

- The schedule is stored in the database (`next_check_at` on each monitor), not in
  memory. Every `APP_SCHEDULER_POLL_INTERVAL_SECONDS` (default 30) the scheduler looks
  for active monitors that are due and checks them, most overdue first, at most
  `APP_MAX_CONCURRENT_CHECKS` (default 4) at a time.
- New, resumed, and URL-changed monitors are checked right away (no wait for the poll).
- After a restart, the first look happens immediately, so anything that became due while
  the backend was down is checked. Missed checks are **not** replayed one by one: an
  overdue monitor is checked once, and its next check is one interval later.
- A failed check is retried only if the problem is temporary (see "Retries"); other
  failures wait for the next regular check.
- Stopping the backend: running checks get `APP_SHUTDOWN_GRACE_SECONDS` (default 10) to
  finish; any still running are stopped, recorded as `interrupted`, and checked again
  after the next start.
- Run **one** backend process only. The scheduler is not designed for several copies.
- `APP_SCHEDULER_ENABLED=false` turns automatic checks off (for troubleshooting).

## Retries

Some failures are temporary and worth asking again; others never go away by asking.

| Retried (temporary) | Not retried (permanent) |
|---|---|
| DNS lookup timed out (`dns_timeout`), could not connect (`connect_error`), timed out (`timeout`), invalid/incomplete response (`bad_response`), HTTP 429, 500, 502, 503, 504 | blocked or invalid URLs, unknown hostname, TLS errors, other HTTP errors (404, 403, …), refused redirects, too large, wrong content type, invalid JSON, invalid expressions, no matches, extraction limits, internal errors |

- At most **2 retries** per scheduled check, after about **1** and **5 minutes**
  (±20 % at random, so monitors that failed together don't all retry at once). Each
  attempt is its own entry in the check history ("Retry 1", "Retry 2").
- `Retry-After` from the website (on 429/503, in seconds or as a date) is respected,
  up to one hour. A retry is never later than the monitor's next regular check: then
  that check simply happens instead. So a retry may come sooner than the minimum
  interval, but retries never add up to more than the monitor's own interval.
- Retries are stored in the database (`next_check_at` and a counter), so they survive a
  restart, and they go through the scheduler like any check (same limits). Pausing or
  editing a monitor cancels a pending retry. Only a successful attempt saves text or
  reports a change, so a change is never reported twice.
- **Pacing**: ChangeJo sends at most one request to a website at a time, with at least
  `APP_FETCH_HOST_SPACING_SECONDS` (default 2) between them, so many monitors (or
  retries) on one site never hammer it. The redirects of one request follow each other
  directly. Waiting for a site does not count against the fetch time limit.

## "Not modified" responses (ETag / Last-Modified)

Many websites label each version of a page (`ETag`, `Last-Modified`). ChangeJo keeps
those labels after a successful check and sends them with the next one; if nothing
changed, the website answers **304 Not Modified** without sending the page again. The
check is then **unchanged**, marked "Not modified (HTTP 304)" in the history.

- The labels are sent only to the exact URL that gave them (never to another site after
  a redirect), only when the last saved text was made with today's settings and rules,
  and only in their standard forms. Changing the URL or what is watched forgets them.
- Websites that ignore them simply send the page as usual. Comparison is still by text:
  a new label with the same text is **unchanged**, never a change.
- Labels in a non-standard form (for example an `ETag` without its quotes) are not
  used; such a site is simply fetched in full every time.

## Database

SQLite file at `data/monitor.db` (git-ignored; change with `APP_DATABASE_PATH`). While
the backend runs you will also see `monitor.db-wal` and `monitor.db-shm` next to it:
they are part of the database (recent changes are kept in the `-wal` file until SQLite
merges them). Never delete or copy them by hand; use the backup tool below.

The backend applies pending schema migrations automatically at startup. Manual
migration commands, from `backend/`:

```bash
uv run alembic upgrade head                          # apply migrations
uv run alembic check                                 # models and migrations in sync?
uv run alembic revision --autogenerate -m "message"  # create a migration after changing models
```

Upgrades keep all data, but an older version of ChangeJo refuses to start on a database
that a newer one has migrated. **Make a backup before upgrading**; going back to the
older version means restoring that backup (checks made since then are lost).

## Backup and restore

**What a backup contains:** every monitor and all of its history (check runs, saved
page versions, changes and diffs). It does **not** contain your settings or secrets
(the `.env` file, including a Telegram token): keep a copy of `.env` yourself if you
need one.

**Don't copy `monitor.db` while the backend runs.** Recent changes live in
`monitor.db-wal`, so a plain copy can be incomplete or damaged (a test shows a
plain copy of a running database can contain no tables at all). The backup tool
uses SQLite's online backup instead, which is safe while the app runs.

All commands run from `backend/`:

```bash
# make a backup (safe while the backend is running)
uv run python -m app.tools.backup create
# -> data/backups/changejo-<UTC date-time>.db, checked, with a summary such as
#    "contains: 2 monitors, 37 check runs, 28 saved page versions, 25 changes"

uv run python -m app.tools.backup create D:/somewhere/changejo.db   # or choose a file

# check a backup and see what it contains (doesn't change anything)
uv run python -m app.tools.backup verify data/backups/changejo-20261225-173903.db
```

Each backup is checked before it is kept (SQLite `integrity_check`, the ChangeJo
tables, the schema version). An existing file is never overwritten. Backups are
ordinary files: keep copies on another disk or computer, since `data/backups/` is on
the same disk as the database.

**Restore** (replaces all current monitors and history with the backup's):

1. **Stop the backend** (Ctrl+C in its terminal). The restore refuses to run while
   the backend has the database open.
2. Restore:
   ```bash
   uv run python -m app.tools.backup restore data/backups/changejo-20261225-173903.db
   ```
   The backup is checked first; if it's damaged nothing changes. The current
   database is kept as `data/monitor.db.before-restore-<date-time>` (delete it
   yourself once you're happy).
3. **Start the backend** again and open the dashboard: the monitors and their history
   are those from the backup. Checks continue from there; monitors that became due in
   the meantime are checked right away.

A backup made by an older version of ChangeJo can be restored: the database is
upgraded automatically at startup. A backup from a *newer* version is refused.

**With Docker** (run from the project folder; PowerShell shown, Bash is the same):

```powershell
# make a backup inside the running container (stored in the data volume)
docker compose exec backend python -m app.tools.backup create
# -> /data/backups/changejo-<UTC date-time>.db; list them with:
docker compose exec backend ls /data/backups

# copy it to this computer (keep copies outside Docker too)
New-Item -ItemType Directory -Force data/docker-backups   # Bash: mkdir -p data/docker-backups
docker compose cp backend:/data/backups/changejo-20261225-181850.db data/docker-backups/
```

Restore a backup file from this computer into Docker:

```powershell
docker compose stop backend
docker compose run --rm --no-deps -v ./data/docker-backups/changejo-20261225-181850.db:/restore.db:ro backend python -m app.tools.backup restore /restore.db
docker compose up -d
```

The same commands move a locally run ChangeJo into Docker: make a backup with the
local version (`uv run python -m app.tools.backup create`, saved in `data/backups/`)
and restore that file into Docker as above (`-v ./data/backups/<file>:/restore.db:ro`).
The replaced Docker database is kept in the volume as
`/data/monitor.db.before-restore-<date-time>`.

How this was verified: `app/tests/test_backup.py` makes backups while the app is
running and writing, restores them, and checks every monitor, check, saved version
and change through the API; it also checks that damaged backups, a running backend
and leftover `-wal` files are handled safely. Each of these safety checks was
removed once to confirm a test fails without it.

## Upgrading

New versions keep all monitors and history: at startup the backend adds what the new
version needs to the database ("migrations"); nothing existing is changed or removed.
Existing monitors keep watching what they watched, and their next check compares with
their last saved version (no new baseline, no change reported just for upgrading).
An upgrade is all or nothing: if a migration fails, the database is left exactly as it
was (since V3; the error is in the backend log). **Always make a backup first**: it is
the only way back to the older version.

**With Docker** (PowerShell shown, Bash is the same), from the project folder:

1. Make a backup and copy it out of Docker; keep a copy of `.env` too:
   ```powershell
   docker compose exec backend python -m app.tools.backup create
   # -> /data/backups/changejo-<UTC date-time>.db
   New-Item -ItemType Directory -Force data/docker-backups
   docker compose cp backend:/data/backups/changejo-20261228-061752.db data/docker-backups/
   ```
2. Get the new version (`git pull`) and rebuild:
   ```powershell
   docker compose up -d --build
   ```
3. Check: `docker compose ps` shows both **(healthy)**; `docker compose logs backend`
   shows a `Running upgrade ... -> ...` line for each migration, then
   `Database schema is up to date`. Open the dashboard: your monitors and history are
   there.

**Running locally**: stop the backend, `uv run python -m app.tools.backup create` (in
`backend/`), `git pull`, `uv sync` (in `backend/`) and `npm ci` (in `frontend/`), then
start both again; the backend migrates the database at startup.

**Going back to the older version.** An older version refuses to start on a database
that a newer one has upgraded (its log says `Can't locate revision`; with Docker the
backend keeps restarting and nothing is changed). To go back, check out the older
version and restore the backup made before the upgrade; checks made since the upgrade
are lost. With Docker, for V2 (for V1 use `6903397`, the last V1 commit):

```powershell
git checkout 6060d8c          # the last V2 commit (git checkout main returns to V3)
docker compose build
docker compose stop backend
docker compose run --rm --no-deps -v ./data/docker-backups/changejo-20261228-061752.db:/restore.db:ro backend python -m app.tools.backup restore /restore.db
docker compose up -d
```

The upgraded database stays in the volume as `/data/monitor.db.before-restore-<date-time>`.

How this was verified (V1 → V2): on a copy of a real V1 database, in a separate
Docker Compose project, with the V1 images and then the V2 images: backup, upgrade,
every old row compared (all unchanged), checks through the dashboard; V1 started on
the upgraded database (refused, nothing changed); the rollback above; and upgrading
again. See [docs/v2-release-report.md](docs/v2-release-report.md).

How this was verified (V2 → V3): the same steps on a copy of a real V2 database, with
the V2 images and then the V3 images (every old row unchanged; the next check
compared with the last V2 version, no new baseline), including V2 refusing the
upgraded database, the rollback above and upgrading again; and a copy of a real V1
database upgraded straight to V3. See [docs/v3-release-report.md](docs/v3-release-report.md).
After upgrading to V3, every monitor has settings version 1 (what it watched before,
no ignore rules); add rules in its **Comparison settings** card when you want them.

## Troubleshooting

| Problem | What to do |
|---------|-----------|
| Dashboard says **"Backend unavailable"** | The backend isn't running or is still starting. Start it (`uv run python -m app` in `backend/`) and look at its terminal for errors. With Docker: `docker compose ps` and `docker compose logs backend`. |
| `docker` gives **"failed to connect to the docker API"** | Docker Desktop isn't running. Start it and wait for "Engine running". |
| ChangeJo **didn't come back** after restarting the PC or Docker | Docker Desktop starts with Windows only if "Start Docker Desktop when you sign in" is on (Settings → General). Containers you stopped yourself (`docker compose stop`, or **Stop** in Docker Desktop's window) stay stopped until you run `docker compose up -d`. `docker compose ps -a` shows them as "Exited". |
| `docker: command not found` right after installing Docker | Close and reopen the terminal (in VS Code: close all windows and reopen). |
| A container stays **"(unhealthy)"** or keeps restarting | `docker compose logs backend` (or `frontend`) shows why, usually a settings error in `.env`. Fix it, then `docker compose up -d`. |
| Backend stops at startup with a **settings error** | The message names the setting (e.g. `APP_TELEGRAM_CHAT_ID`). Fix it in `.env`. Secret values are never printed in these messages. |
| **Port already in use** (8000 or 3000) | Another copy is still running. Close it, or find it with `netstat -ano \| findstr :8000` (Windows) and stop that process. |
| Edited `.env` but nothing changed | The backend reads `.env` only when it starts: restart it. With Docker use `docker compose up -d` (`restart` keeps the old settings). |
| A monitor keeps **failing** | Open its **Check history**: the error says why (timeout, HTTP error, not HTML, blocked address). Pages that need JavaScript or a login can't be monitored (see Known limitations). |
| A monitor fails with **"The ignore rules removed everything"** (`all_content_ignored`) | A rule is broader than meant, or the page changed so that only ignored parts are left. Open **Edit**, use **Preview with these settings**, and narrow or remove the rule. |
| A URL is **blocked** | Private, local and internal addresses are refused on purpose (see Fetch security). This can't be turned off. |
| Telegram test: **"Unauthorized" (401)** | The bot token is wrong. Copy it again from @BotFather. |
| Telegram test: **"Forbidden: the bot can't send messages to the bot" (403)** | The chat ID is the bot's own ID. Use `getUpdates` to find yours (see Telegram set-up). |
| Telegram test: **"Bad Request: chat not found" (400)** | Wrong chat ID (often `update_id` was copied), or you haven't pressed **Start** in the bot's chat. |
| Telegram test: **"Forbidden: bot was blocked by the user"** | Unblock the bot in Telegram and press **Start**. |
| Restore says **"The database is in use"** | Stop the backend first, then restore. |
| After going back to an older version the backend **keeps restarting** (`Can't locate revision`) | The database was upgraded by a newer version. Restore the backup made before the upgrade (see Upgrading), or return to the newer version. |
| Dashboard data looks wrong after a restore | Make sure you restarted the backend. The previous database is still in `data/monitor.db.before-restore-*` if you need to go back. |

The backend's terminal (with Docker: `docker compose logs -f backend`) shows what it
does (checks, failures, Telegram warnings). Set `APP_LOG_LEVEL=DEBUG` in `.env` for
more detail.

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
  a login, or that block automated requests cannot be monitored. The same goes for JSON
  APIs that need a key or token.
- CSS selectors and XPath see the HTML the server sends, not what JavaScript builds in
  the browser. JSONPath follows RFC 9535 without the regular-expression functions
  (`match`, `search`).
- Ignore rules remove whole elements (or JSON values), not one attribute or part of
  a text, and see the same server HTML. A broad rule can hide real changes: watch its
  match counts. "Ignore letter case" is for web pages only. There are no notification
  thresholds and no manual baseline reset (a settings change starts a baseline).
- Retries: at most 2 per scheduled check; a site that is down for longer simply fails
  until its next regular check.
- Backups are not automatic: run the backup command yourself (for example weekly) and
  keep a copy outside this computer.
- **Change URL** on a monitor's page does not show a preview first (Add monitor does).
  Its first check runs right away; if the new URL is blocked or fails, that shows in
  the monitor's status and check history.
- The dashboard is not live-pushed: it refreshes every 10–15 seconds (and when the
  browser tab becomes visible again).
- Unknown monitor/change IDs show a "not found" page in the browser, but the HTTP
  status of that page is still 200 (the check happens client-side).
