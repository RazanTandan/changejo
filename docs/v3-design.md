# ChangeJo V3 — audit and design (V3 milestone 0)

Status: **approved by the founder on 28 Dec 2026** (all 8 decisions in section 6).
V3-1 is built; where it differs from this proposal, section 3.10 says so and why.
Date: 28 Dec 2026. Audited code: commit `6060d8c` (V2 complete, see
[v2-release-report.md](v2-release-report.md)).

V3 goal (from the founder's roadmap): help tell meaningful changes from routine
noise, **without silently hiding real changes**: per-monitor ignore rules,
conservative and versioned normalization, better text and JSON diffs, deterministic
summaries, and versioned comparison settings with deliberate baselines. No AI, no
guessing.

## 1. Audit results

Checks re-run on 28 Dec 2026 on `6060d8c`: see section 7 (all passed).

How a V2 check compares today (`services/content.py`, `services/checks.py`):
fetch → extraction by mode (whole page / CSS / XPath / whole JSON / JSONPath) →
the standard text normalization (HTML modes) or canonical JSON → bounded length →
SHA-256 → compare with the latest observation of the same `url_revision`, settings
and `extractor_version` → baseline / unchanged / changed with a unified diff.
The observation stores **one** text (`extracted_text`), which is both what was
extracted and what was compared.

### Capability matrix (V3 requirements against V2)

| V3 requirement | Status in V2 | Where / evidence |
|---|---|---|
| Conservative normalization (NFC, line endings, trim, collapse spaces and blank lines, case-sensitive, keeps numbers/dates/punctuation/order) | ✅ exactly these rules, idempotent, tested | `normalization.py`, `test_normalization.py` |
| Normalization documented and versioned | ⚠️ documented in the module; versioned only implicitly through `extractor_version` | `content.py` |
| HTML ignore rules (CSS/XPath) | ❌ missing | — |
| JSON ignore rules (JSONPath) | ❌ missing | — |
| Separate extracted vs comparison representation | ❌ one text per observation | `Observation.extracted_text` |
| Versioned comparison configuration, referenced by each observation | ⚠️ partly: each observation stores mode, expression, extractor version; no ignore/normalization settings exist yet; no version number or history | `models.py`, `_comparable` |
| Settings change = deliberate new baseline, no false change alert | ✅ for URL and extraction settings (`url_revision`), confirmation dialog in the UI | `monitors._start_new_baseline`, `MonitorDetail.tsx` |
| Text diff: additions/removals clear, bounded, truncation explicit, escaped | ✅ unified diff, +/− markers and screen-reader labels, size and time bounds, "approximate"/"truncated" notices | `diff.py`, `DiffView.tsx`, `ChangeView.tsx` |
| Compact change summary | ⚠️ added/removed line counts stored and shown; no per-change summary for JSON | `ChangeEvent.added_lines/removed_lines` |
| Word-level highlights in changed lines | ❌ | — |
| Structured JSON diff (paths added/removed/changed) | ❌ JSON changes are shown as a line diff of canonical JSON | — |
| Old/new versions accessible from a change | ✅ | change page links both observations |
| Notification thresholds | ❌ (optional in the roadmap) | — |
| Manual baseline reset | ❌ (optional in the roadmap) | — |
| Preview of what is compared | ✅ one stage (selected text); ❌ no before/after rules or normalization | `preview.py`, `PreviewResult.tsx` |
| Never label a failed latest attempt "unchanged" | ✅ status badge shows the last attempt's result | `ui.tsx` (`MonitorStatusBadge`) |

Nothing in V3 exists yet, so there is nothing to duplicate. The V1/V2 normalization
already *is* the roadmap's conservative default, which keeps the upgrade simple: for
monitors without rules, V3's comparison text is the same text as today, so **no
monitor needs a new baseline at upgrade** (section 3.8).

### Measured facts that shape the design

- **JSONPath locations.** The pinned `jsonpath-rfc9535` returns, for every match, its
  exact location (`$['a'][0]['id']`, as a tuple `('a', 0, 'id')`). So JSON ignore
  rules can remove exactly the matched values, and the JSON diff can name stable
  paths. Tested on 28 Dec.
- **Two HTML trees.** CSS selectors run on BeautifulSoup's tree (soupsieve), XPath on
  lxml's tree; a monitor may mix them (for example an XPath selection with a CSS
  ignore rule). Both trees come from the same lxml parser: on 6 samples (clean, messy,
  unusual tags, httpbin, a real 1,522-element Wikipedia page) the two trees had the
  **same elements in the same order**. So a match in one tree can be found in the
  other by its position, with the tag names as a cross-check (section 3.2).
- **Storage.** The founder's database holds 28 saved versions with 39 KB of text in
  total (largest 1.4 KB). Keeping a second text per version (the comparison text) is
  cheap; it is stored only when it differs from the extracted text.

## 2. Design principles applied

- **Nothing is hidden by default.** No automatic rules, no guessed "dynamic" content,
  every optional transformation off by default and explained in the UI.
- **Explainable**: every version records what was extracted, what was compared, which
  rules removed how much, and the settings version used.
- **History is never rewritten**: old texts, hashes and diffs stay as they are; new
  formats live next to old ones with explicit version fields.
- Additive migrations; V1/V2 data stays readable; same security boundaries (rules
  run in the same time-limited worker as selections; no code, no regex).
- Keep simple monitoring simple: the Add-monitor form does not change; the new
  settings live on the monitor page.

## 3. Proposed design

### 3.1 The V3 comparison pipeline

```
Safe fetch → parse (HTML or JSON)
  → extraction (V2 modes)                  ─┐
  → ignore rules, inside the watched part   │  one worker process,
  → standard normalization (V1 rules)       │  one time limit
  → optional normalization options          ─┘
  → comparison text → SHA-256 → compare with the previous comparable version
  → changed: unified diff + (JSON) structural diff + summary → change event
  → optional Telegram message (unchanged rules)
```

Two texts per saved version:

- `extracted_text`: the watched part **without** ignore rules (standard normalization
  only). Always kept, so you can see what was fetched and what rules removed.
- `comparison_text` (new): what was actually compared. Stored only when it differs;
  empty means "same as `extracted_text`" (true for every V1/V2 version, and for
  monitors without rules or options). `content_hash` is the hash of the comparison
  text, which for old rows is unchanged by definition.

The diff is made from the comparison texts, so it shows exactly what was compared
(ignored parts never appear in it).

### 3.2 HTML ignore rules

- Per monitor, an ordered list of up to **20** rules, each a CSS selector or an XPath
  (max 1000 characters), validated on save like V2 expressions (same libraries, same
  XPath restrictions: standard functions only, no extensions, no regex).
- **Order: select first, then ignore inside.** The watched part (whole page, or the
  CSS/XPath selection) is chosen first; rules then remove elements **inside** it.
  An XPath rule is evaluated on the whole document (so `//span[@class="date"]` works
  as written) and only its matches inside the watched part count. A rule's **match
  count** is the number of elements it removed inside the watched part.
- Rules must select **elements**. An XPath rule that returns text, attributes or a
  number (e.g. `count(//p)`) is refused when the check or preview runs, with a clear
  message. (Removing text nodes or attributes is a possible later extension.)
- **Overlaps**: rules are independent; each one's count is what it alone matches;
  the removed set is their union (an element inside a removed element is simply gone).
  Order does not change the result.
- **Mixing CSS and XPath**: each rule runs on its own tree; matches are carried over
  to the tree the extraction uses by document position, verified by tag name; if the
  trees ever disagree the check fails with `extraction_failed` instead of guessing.
- A rule that matches nothing is a **visible warning** in the preview and on the
  version (its count is 0), not an error: content may come and go.
- **If the rules remove everything**, the check fails with a new code
  `all_content_ignored` ("the ignore rules removed everything that is watched; the
  last saved text is kept"), never an empty baseline. A failure category is added.
- Limits: total removed elements ≤ `APP_EXTRACTION_MAX_MATCHES`; time: the existing
  worker time limit covers extraction plus rules.

### 3.3 JSON ignore rules

- Up to **20** JSONPath rules (RFC 9535, same restrictions as V2: no regex functions).
- **Order: select first, then ignore inside**, as for HTML. For whole JSON the watched
  part is the whole document; for JSONPath it is each selected value.
- A matched **object member** is removed from its object; a matched **array element**
  is removed from its array, and the remaining elements keep their order. The parent
  object or array is never removed unless a rule selects it itself (an object left
  empty stays `{}`). A rule matching the watched value itself (e.g. `$`) removes it;
  if nothing is left, `all_content_ignored` as above.
- Matches are removed by their exact location, deepest first, so removing one never
  shifts the location of another. Counts and overlaps as for HTML.
- The stored raw JSON is never changed (only the comparison text is filtered).

### 3.4 Normalization

- The V1/V2 rules become the fixed **standard normalization**, version `text-1`,
  documented step by step in the README (they are the roadmap's conservative
  defaults). They are not configurable: switching them off would only add noise.
- Optional options (off by default, each explained in the UI, each a new baseline):
  - **Ignore letter case** (`casefold`): "Sold out" and "SOLD OUT" compare equal. The
    comparison text and its diff are then shown in lower case, and the UI says so.
  - Nothing else is proposed for V3. The roadmap forbids removing numbers, dates,
    punctuation or URLs, sorting, or blanket lowercasing by default; real noise
    (timestamps, counters, ads) is better handled by explicit ignore rules, which say
    exactly what they remove.
- JSON: canonical JSON stays as in V2 (`json-1`); no JSON normalization options.
- Preview shows each stage that differs: watched text → after ignore rules → compared
  text (lower case if chosen), with each rule's match count.

### 3.5 Versioned comparison settings

New table **`comparison_configs`**: one immutable row per version of a monitor's
settings.

| Column | Meaning |
|---|---|
| `id`, `monitor_id` (cascade delete), `version` (1, 2, 3… per monitor) | identity |
| `extraction_mode`, `extraction_expression` | as in V2 |
| `ignore_rules` | JSON list of `{"kind": "css"\|"xpath"\|"jsonpath", "expression": "…"}` |
| `normalization` | JSON object, e.g. `{"profile": "text-1", "ignore_case": false}` |
| `comparison_format` | e.g. `text-1`, `json-1` (bumped when the pipeline's output changes) |
| `created_at` | when these settings started |

- `monitors.config_id` → the current version; `observations.config_id` → the version
  that produced the text. Two versions are comparable only if they have the **same
  `config_id`** (and `url_revision`, kept as today).
- Any settings change creates a new version and starts a new baseline (as V2 already
  does for extraction settings): confirmation dialog with before/after preview, no
  change alert, old versions and history kept. The check history shows "Settings
  changed (version N)" at that point.
- A table rather than a JSON column on every row: it gives a readable settings history
  per monitor, keeps rows small, and makes "which settings produced this text" a
  single join. (The roadmap allows either; for a single-user app both are fine.)

### 3.6 Diffs and summaries

- **Text** (stored format unchanged, `diff_format = "unified-1"` for old and new
  changes): the change page gains a compact summary line ("3 lines added, 1 removed;
  2 parts ignored by rules"), **word-level highlights** inside changed line pairs
  (computed in the browser from the stored diff, bounded, rendered as text), long
  lines wrapped, truncation notices as today.
- **JSON structural diff** (`diff_format = "json-1"`, stored next to the unified diff
  as a bounded JSON list): changed scalar values (old and new), added paths, removed
  paths, with stable paths written `$.features.new_dashboard`
  (`$['odd key']` when needed). **Arrays**: unchanged elements are matched in order
  (longest common subsequence over the elements' canonical text, like a line diff),
  so inserting one element reports one addition, not a change of every later index;
  a run of replaced elements of equal length is compared element by element. No IDs
  are assumed. Limits: depth 64, at most 200 reported changes (then "and N more"),
  output size bounded; truncation shown. Described in the UI as a structural
  comparison, not "meaning". For JSONPath monitors the selected values are treated as
  a list (`$[0]`, `$[1]`, … of the results).
- **Summary counts** stored on the change event (new columns): `paths_added`,
  `paths_removed`, `paths_changed` (JSON), plus `ignored_count` on each version (how
  much the rules removed). Deterministic, no LLM.
- Old change events keep showing exactly as today.

### 3.7 UI

- Add monitor: **unchanged** (simple monitoring stays simple).
- Monitor page: a new **"Comparison settings"** card, collapsed by default, with
  sections *What to watch* (moved from Edit), *Ignore rules* (list, add, remove,
  match counts from the last check, warning that broad rules can hide real changes),
  *Normalization* (the standard rules explained, the "ignore letter case" option).
  Saving shows the before/after preview and the new-baseline confirmation.
- Change page: summary line, word highlights, JSON path list for JSON monitors,
  "ignored by rules" summary, the settings version, links to both versions.
- Saved version page: "what was extracted" and "what was compared" when they differ.

### 3.8 Database changes (Alembic, additive)

| Table | Change |
|---|---|
| new `comparison_configs` | as in 3.5 |
| `monitors` | `config_id` |
| `observations` | `config_id`, `comparison_text` (NULL = same as `extracted_text`), `ignored_count` (NULL = no rules) |
| `change_events` | `diff_format` (default `unified-1`), `structured_diff` (NULL), `paths_added/removed/changed` (NULL) |

Migration: for every monitor, one config row per distinct (mode, expression) found
in its versions and current settings, numbered in order of first use; every existing
observation points to the config that matches its own mode and expression; no rules,
standard normalization. **No text or hash is rewritten**, and since the comparison
text of a monitor without rules is the same text as today, existing monitors continue
comparing without a new baseline. Tested on copies of the founder's real database
(V1 and V2 versions). Rollback as for V2: restore the pre-upgrade backup.

### 3.9 Deferred (roadmap "optional")

- **Notification thresholds** (notify only if ≥ N lines/paths changed): proposed to
  defer. Every change would still be recorded, but it adds a second notion of
  "change" to explain; it can be added later without schema changes to history.
- **Manual baseline reset**: proposed to skip. A check always compares with the
  latest version, so a reset adds little; settings changes already start baselines.

### 3.10 As built in V3-1 (differences from 3.5 and 3.8)

- **No `monitors.config_id`.** A monitor's current settings version is its newest
  one (highest `version`), so there is no circular reference between `monitors` and
  `comparison_configs` and nothing to keep in step. The monitor's own
  `extraction_mode`/`extraction_expression` stay (V2 API) and always equal the newest
  version's; if they ever don't (a bug or a hand-edited database), the next check
  records a new version and starts a baseline instead of comparing with the wrong
  settings.
- **`comparison_format` is stored on each observation**, not on the settings row. It
  names code rules, which can change while settings rows are immutable. Two versions
  are compared only if they have the same `config_id`, `url_revision`,
  `extractor_version` and `comparison_format`; a 304 stands for the last text only
  under the same conditions.
- **`normalization` is `{}`** (no options) rather than `{"profile": "text-1", ...}`:
  the standard rules are not a setting, and their version is part of the comparison
  format (`text-1` for HTML = standard normalization `text-1` and nothing else;
  `json-1` for JSON = canonical JSON). Options added in V3-3 appear as keys.
- **Migration**: one settings version per *period* of unchanged extraction settings,
  in check order (whole page → CSS → whole page gives versions 1, 2, 3), rather than
  per distinct settings, so the numbering is the real settings history and matches
  how new edits are numbered.
- **Upgrades are now all or nothing** (found while testing this migration): Python's
  sqlite3 committed every schema statement at once, so a migration failing halfway
  left a half-upgraded database that neither version could start on. Migrations now
  run in one explicit transaction (`app/db/migrate.py`); a failure leaves the database
  exactly as it was (`test_a_failed_upgrade_changes_nothing`).
- `ignored_count` (observations) comes with the ignore rules in V3-2; the
  `change_events` columns with the diffs in V3-4.

### 3.11 As built in V3-2 (differences from 3.2, 3.3, 3.7 and 3.8)

- **Counts per rule**: `observations.ignored_counts` is a JSON list with one count per
  rule of the observation's settings version (NULL = the version has no rules), not a
  single `ignored_count`, so each check shows which rule removed what. Migration
  `b2863213b015` adds the column with a CHECK that it is a JSON array.
- **All rules are evaluated on the whole document**, CSS rules too (not only XPath);
  only matches inside the watched part that the text would show count and are
  removed. A match inside a hidden or script element counts 0.
- **Match limit per rule**, not on the total: each rule may match at most
  `APP_EXTRACTION_MAX_MATCHES` elements or values in the whole document
  (`too_many_matches` names the rule), which also bounds the work before filtering.
- **Mixing trees**: positions are carried over between the BeautifulSoup and lxml
  trees and verified by tag name; the error message says which kind of rule fits
  (CSS for the whole page or a CSS selection, XPath for an XPath selection).
- **JSON** removal works on the location tuples of RFC 9535 nodes: a rule match at or
  below a watched value is removed from a filtered copy (`_without`); untouched parts
  are shared, never copied or changed.
- **"All ignored"** means: the extracted text is not empty and the compared text is.
  An empty page or selection with rules is not "all ignored" (it behaves as before).
  The preview shows a warning instead of failing; checks fail with
  `all_content_ignored` (failure category `all_ignored`, permanent: no retries).
- Rules always run in the time-limited worker process, also for the whole page or
  whole JSON (whose extraction alone stays in a thread).
- **Mode switches**: an edit to a mode whose kind of rules differs is refused (422)
  unless the same request replaces the rules; an edit that sends no rules keeps the
  current ones.
- **UI**: the rules editor (list, add, remove, preview with the draft rules, save
  with the new-baseline confirmation) is a section of the monitor's Edit panel; the
  "Comparison settings" card of 3.7 comes with V3-5. The monitor page lists the
  current rules; a saved version's page shows each rule's count and the compared text.
  Add monitor is unchanged (rules are added after creation; the API accepts them on
  create).

### 3.12 As built in V3-3 (differences from 3.4 and 3.7)

- **Stored as** `comparison_configs.normalization = {}` (no options) or
  `{"ignore_case": true}`; no migration was needed (the column and its CHECK came with
  V3-1). The comparison format stays `text-1`: the options are part of the settings
  version, and versions are never compared with each other.
- **Ignore letter case** = `str.casefold()` and then NFC again, applied after the
  ignore rules to the comparison text only (and bounded by the text limit again,
  since folding can lengthen text, e.g. "ß" → "ss"). Web page modes only: refused
  (422) for JSON on create, edit and preview; a switch to JSON needs it turned off in
  the same edit; a hand-edited database can still not fold JSON (the pipeline checks
  the format). Folding is linear, so it never needs the worker by itself.
- **Pre/post preview**: the preview returns `raw_text`, the text before the standard
  normalization (web pages: the rendered text; JSON: the response body as received),
  capped like `text` and null when the same. The UI shows it collapsed above the
  monitored text, with what the clean-up does.
- **UI**: the V3-2 rules editor became **"What is compared"** (ignore rules and the
  letter case option, one preview, one save, one new-baseline confirmation) in the
  Edit panel. The monitor page, saved versions and the change page say when letter
  case is ignored (the change page explains why the diff is in lower case).
- **Tests**: `test_comparison_options.py` checks that numbers, dates, prices,
  punctuation, URLs and line order survive the standard normalization and the option,
  the documented order of the steps, that folded text stays normalized, and the API.

### 3.13 As built in V3-4 (differences from 3.6 and 3.8)

- **Stored as** new nullable columns on `change_events` (migration `5c2e9f1a7d43`,
  additive): `diff_format` (NOT NULL, server default `unified-1`, so every existing
  change is `unified-1`), `json_diff`, `paths_added`, `paths_removed`, `paths_changed`.
  `json_diff` is an object, not a bare list: `{"changes": [{op, path, old, new}],
  "truncated", "approximate"}`. CHECK constraints: the format is one of the two, and
  the structural diff and its three counts exist exactly when the format is `json-1`.
  The unified diff is still stored and shown for every change.
- **Ignored counts** are not stored on the change: the change page sums the current
  version's per-rule counts (V3-2's `ignore_rules[].match_count`).
- **Matching arrays** reuses the line diff's bounded matcher
  (`diff.matching_opcodes`) over each element's compact canonical JSON (sorted keys).
  An equal-length replaced run is compared pairwise (paths use the new positions);
  otherwise its old elements are removed (old positions) and the new ones added (new
  positions). Arrays over 5,000 elements on either side use the matcher's bounded
  fallback and mark the diff `approximate`.
- **Limits**: 200 listed changes (all counted), values cut at 200 and paths at 300
  characters (with "…"), nesting bounded by the JSON parser's depth limit. The diff is
  computed in the worker thread with the unified diff.
- **Fallback**: when either compared text is not valid JSON (the comparison text was cut
  at the size limit) the change is `unified-1`. HTML changes are always `unified-1`.
- **Word highlights** are computed in the browser (LCS over word, space and
  punctuation tokens; lines up to 2,000 characters and 400 tokens; pairs with no shared
  word are not highlighted), rendered as React text.
- **Telegram**: JSON changes add "Values: X changed, Y added, Z removed".
- **Tests**: `test_json_diff.py` (nested objects, arrays, type changes, null,
  JSONPath lists, path escaping, bounds and large changes, the API, the V1 upgrade,
  the constraints, the notification). `test_database.py` now also compares every CHECK
  constraint of the models with the migrated database (Alembic's own comparison
  ignores them).

### 3.14 As built in V3-5 (differences from 3.5 and 3.7)

- **Comparison settings card** on the monitor page (`components/ComparisonSettings.tsx`),
  a collapsed `<details>` whose summary names the settings version and what it does
  ("version 3 · Whole page · 1 ignore rule"). Sections: *What is watched* (moved out
  of Edit), *Ignore rules* and *Normalization* (the six standard steps, or canonical
  JSON, explained; the letter case option). Edit keeps name, interval and URL. The
  forms are remounted for each new settings version, so they always start from it.
- **No "Settings changed" history event.** The check history instead gives each run
  its `settings_version` and each baseline a `baseline_reason` (`first_check`,
  `new_url`, `new_settings`, `new_text_rules`), derived from the saved version just
  before it (`services/history.py`, one small query per baseline on the page). This
  is exact because a check compares only with the newest saved version of the same
  URL revision and a settings edit starts a new revision; it needs no migration and
  also explains V1/V2 history. A URL change wins over a settings change made in the
  same edit.
- **Settings history**: `GET /api/monitors/{id}/settings-versions` and a fourth
  history tab, *Settings*, with each version's contents and how many saved versions
  it made.
- **Change diagnostics**: the change page links both saved versions, notes a text cut
  at the size limit and a URL changed since, and has a collapsed *How this change was
  found* list (watched part and match counts, settings version, comparison format,
  each rule's count now and before, letter case, diff mode and truncation). The saved
  version page shows its settings version and format.
- **Not built** (as decided in V3-0): notification thresholds, manual baseline reset.

## 4. Milestones (as in the roadmap)

| # | Content | Ends with |
|---|---|---|
| V3-1 | Comparison pipeline: `comparison_configs`, `comparison_text`, versioned normalization (`text-1`), migration, V2 behavior unchanged | Old monitors identical, migration tested on a real-data copy |
| V3-2 | Ignore rules: HTML (CSS/XPath) and JSON (JSONPath), validation, counts, preview stages, warnings, limits | Usable ignore rules |
| V3-3 | Normalization: the explained standard rules, "ignore letter case", pre/post preview, tests that numbers/dates/prices/order survive | |
| V3-4 | Diffs: summary, word highlights, JSON structural diff, bounds, tests for nested objects, arrays, large changes | |
| V3-5 | UI/history: Comparison settings card, settings versions in history, change diagnostics | |
| V3-6 | Release verification: V1/V2 database copies, full suites, upgrade and restore, V3 checklist, report | V3 done |

Each milestone: concepts explained first, tests, mutation check where rules or
security-relevant code change, all checks, one commit, stop for approval.

## 5. Risks

| Risk | Mitigation |
|---|---|
| Broad ignore rules hide real changes | Never automatic; counts visible on every check; warning in the UI; one-click removal; rules removing everything fail loudly |
| CSS and XPath rules on different trees | Same parser (measured identical); matches carried over by position and verified by tag; mismatch = clear failure |
| Slow rule expressions | Same worker process and time limit as V2 selections; rule and match limits |
| Upgrade forcing new baselines or false changes | Comparison text identical for monitors without rules; hashes never rewritten; migration tested on real copies |
| JSON diff noise for arrays | Order-preserving matching of unchanged elements; bounded output; "structural, not semantic" wording |
| Two texts per version doubling storage | Comparison text stored only when different; measured: tiny for this database |

## 6. Decisions for the founder

1. **Order**: ignore rules work *inside* the watched part (select first, then ignore).
   Recommended.
2. **Rules select elements / values only** (no text nodes or attributes in V3), at
   most 20 per monitor. Recommended.
3. **Rules removing everything** → the check fails (`all_content_ignored`), the last
   text is kept. Recommended.
4. **Normalization**: keep today's rules as the fixed standard; one optional setting,
   "Ignore letter case". Recommended. (Alternative: no options at all in V3.)
5. **JSON arrays**: match unchanged elements in order (like a line diff) rather than
   comparing index by index. Recommended.
6. **Defer** notification thresholds; **skip** manual baseline reset. Recommended.
7. **Where settings live**: the monitor page's new "Comparison settings" card; the
   Add-monitor form stays as it is. Recommended.
8. **Settings history** as a separate table (`comparison_configs`). Recommended.

## 7. Checks run for this audit (28 Dec 2026, commit `6060d8c`)

Backend ruff, format, mypy (82 files) and **934 tests passed**; frontend lint,
format, typecheck, **78 tests passed**, production build OK.
