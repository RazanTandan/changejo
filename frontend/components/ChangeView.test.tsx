// @vitest-environment jsdom

import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ChangeView, ObservationView } from "@/components/ChangeView";
import { fakeApi, json } from "@/test-utils/fakeApi";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("ChangeView and ObservationView", () => {
  it("show 'not found' for a 404, whatever its message", async () => {
    fakeApi({
      "GET /changes/5": () => json({ detail: "Gone", code: "not_found" }, 404),
      "GET /observations/5": () => json({ detail: "Gone", code: "not_found" }, 404),
    });
    render(<ChangeView id="5" />);
    expect(await screen.findByText("Change not found")).toBeTruthy();
    cleanup();
    render(<ObservationView id="5" />);
    expect(await screen.findByText("Saved version not found")).toBeTruthy();
  });

  it("show a retryable error for other failures", async () => {
    fakeApi({ "GET /changes/5": () => json({ detail: "Backend unavailable" }, 502) });
    render(<ChangeView id="5" />);
    expect(await screen.findByText(/Backend unavailable/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });

  it("reject malformed ids without calling the API", () => {
    const api = fakeApi({});
    render(<ChangeView id="1;drop" />);
    expect(screen.getByText("Change not found")).toBeTruthy();
    expect(api.fetch).not.toHaveBeenCalled();
  });
});

describe("ObservationView with ignore rules", () => {
  const OBSERVATION = {
    id: 5,
    monitor_id: 1,
    url_revision: 2,
    fetched_at: "2026-12-28T10:00:00Z",
    requested_url: "https://example.com/news",
    final_url: "https://example.com/news",
    http_status_code: 200,
    content_type: "text/html",
    content_hash: "h",
    text_length: 20,
    text_truncated: false,
    response_bytes: 100,
    extractor_version: "1",
    extraction_mode: "html_full_page",
    extraction_expression: null,
    match_count: null,
    settings_version: 2,
    comparison_format: "text-1",
    extracted_text: "Headline\n\n28 December",
    comparison_text: "Headline",
    ignore_rules: [
      { kind: "css", expression: ".date", match_count: 1 },
      { kind: "xpath", expression: "//aside", match_count: 0 },
    ],
    ignore_case: false,
  };

  it("shows what each rule removed and what was compared", async () => {
    fakeApi({ "GET /observations/5": () => json(OBSERVATION) });
    render(<ObservationView id="5" />);
    const label = await screen.findByText("Ignore rules");
    expect(label.nextElementSibling?.textContent).toBe(
      "CSS selector: .date — removed 1 elementXPath: //aside — removed 0 elements",
    );
    expect(screen.getByText(/What was compared \(8 characters/)).toBeTruthy();
    expect(screen.getByLabelText("Compared text").textContent).toBe("Headline");
    expect(screen.getByText("Settings").nextElementSibling?.textContent).toBe(
      "version 2 · page text after the standard clean-up (text-1)",
    );
  });

  it("shows neither without rules", async () => {
    fakeApi({
      "GET /observations/5": () =>
        json({ ...OBSERVATION, comparison_text: null, ignore_rules: [] }),
    });
    render(<ObservationView id="5" />);
    await screen.findByText("Fingerprint");
    expect(screen.queryByText("Ignore rules")).toBeNull();
    expect(screen.queryByText(/What was compared/)).toBeNull();
  });
});

describe("letter case on saved versions and changes", () => {
  const observation = (overrides: Record<string, unknown>) => ({
    id: 5,
    monitor_id: 1,
    url_revision: 1,
    fetched_at: "2026-12-28T10:00:00Z",
    requested_url: "https://example.com/news",
    final_url: "https://example.com/news",
    http_status_code: 200,
    content_type: "text/html",
    content_hash: "h",
    text_length: 8,
    text_truncated: false,
    response_bytes: 100,
    extractor_version: "1",
    extraction_mode: "html_full_page",
    extraction_expression: null,
    match_count: null,
    settings_version: 1,
    comparison_format: "text-1",
    extracted_text: "SOLD OUT",
    comparison_text: "sold out",
    ignore_rules: [],
    ignore_case: true,
    ...overrides,
  });

  it("says a saved version was compared in lower case", async () => {
    fakeApi({ "GET /observations/5": () => json(observation({})) });
    render(<ObservationView id="5" />);
    const label = await screen.findByText("Letter case");
    expect(label.nextElementSibling?.textContent).toBe("ignored (compared in lower case)");
    expect(screen.getByText("What was compared (8 characters, in lower case)")).toBeTruthy();
    expect(screen.getByLabelText("Saved page text").textContent).toBe("SOLD OUT");
  });

  it("explains a lower-case diff", async () => {
    const change = (ignoreCase: boolean) => ({
      id: 3,
      monitor_id: 1,
      created_at: "2026-12-28T11:00:00Z",
      previous_observation_id: 4,
      current_observation_id: 5,
      added_lines: 1,
      removed_lines: 1,
      diff_truncated: false,
      diff_approximate: false,
      monitor_name: "News",
      monitor_url: "https://example.com/news",
      diff_text: "-price: 1\n+price: 2",
      previous_observation: observation({ id: 4, ignore_case: ignoreCase }),
      current_observation: observation({ ignore_case: ignoreCase }),
    });
    fakeApi({ "GET /changes/3": () => json(change(true)) });
    render(<ChangeView id="3" />);
    expect(await screen.findByText(/the changes are shown in lower case/)).toBeTruthy();
    cleanup();
    fakeApi({ "GET /changes/3": () => json(change(false)) });
    render(<ChangeView id="3" />);
    await screen.findByText("What changed");
    expect(screen.queryByText(/the changes are shown in lower case/)).toBeNull();
  });
});

describe("ChangeView summary and JSON diff", () => {
  const observation = (overrides: Record<string, unknown>) => ({
    id: 5,
    monitor_id: 1,
    url_revision: 1,
    fetched_at: "2026-12-28T10:00:00Z",
    requested_url: "https://example.com/api",
    final_url: "https://example.com/api",
    http_status_code: 200,
    content_type: "application/json",
    content_hash: "h",
    text_length: 10,
    text_truncated: false,
    response_bytes: 100,
    extractor_version: "1",
    extraction_mode: "json_full",
    extraction_expression: null,
    match_count: null,
    settings_version: 1,
    comparison_format: "json-1",
    extracted_text: "{}",
    comparison_text: null,
    ignore_rules: [],
    ignore_case: false,
    ...overrides,
  });
  const change = (overrides: Record<string, unknown>) => ({
    id: 3,
    monitor_id: 1,
    created_at: "2026-12-28T11:00:00Z",
    previous_observation_id: 4,
    current_observation_id: 5,
    added_lines: 2,
    removed_lines: 1,
    diff_truncated: false,
    diff_approximate: false,
    diff_format: "json-1",
    paths_added: 1,
    paths_removed: 1,
    paths_changed: 1,
    monitor_name: "API",
    monitor_url: "https://example.com/api",
    diff_text:
      '--- previous\n+++ current\n@@ -1 +1,2 @@\n-"price": 10\n+"price": 12\n+"tag": "<b>new</b>"',
    previous_observation: observation({ id: 4 }),
    current_observation: observation({
      ignore_rules: [{ kind: "jsonpath", expression: "$.time", match_count: 2 }],
    }),
    json_diff: {
      changes: [
        { op: "changed", path: "$.price", old: "10", new: "12" },
        { op: "added", path: "$['a tag']", old: null, new: '"<b>new</b>"' },
        { op: "removed", path: "$.items[0]", old: '{"n":1}', new: null },
      ],
      truncated: false,
      approximate: false,
    },
    ...overrides,
  });

  it("shows a summary line and the changes by path, as text", async () => {
    fakeApi({ "GET /changes/3": () => json(change({})) });
    const { container } = render(<ChangeView id="3" />);
    const label = await screen.findByText("Summary");
    expect(label.nextElementSibling?.textContent).toBe(
      "2 lines added, 1 removed · 1 value changed, 1 added, 1 removed · 2 parts ignored by rules",
    );
    expect(screen.getByText("What changed in the data")).toBeTruthy();
    expect(screen.getByText("Line by line")).toBeTruthy();
    const items = within(screen.getByRole("list", { name: "Changed values" })).getAllByRole(
      "listitem",
    );
    expect(items.map((item) => item.textContent)).toEqual([
      "Changed $.price10 →  became 12",
      `Added $['a tag']"<b>new</b>"`,
      'Removed $.items[0]was {"n":1}',
    ]);
    expect(container.querySelector("b")).toBeNull();
    expect(screen.queryByText(/more change/)).toBeNull();
    expect(screen.queryByText(/too large to match item by item/)).toBeNull();
    expect(screen.queryByText(/\$\[0\] is the first one/)).toBeNull();
  });

  it("says how many changes are not listed, and when the diff is approximate", async () => {
    fakeApi({
      "GET /changes/3": () =>
        json(
          change({
            paths_changed: 250,
            json_diff: {
              changes: [{ op: "changed", path: "$[0]", old: "1", new: "2" }],
              truncated: true,
              approximate: true,
            },
            current_observation: observation({ extraction_mode: "json_path" }),
          }),
        ),
    });
    render(<ChangeView id="3" />);
    expect(await screen.findByText(/and 251 more changes, not listed/)).toBeTruthy();
    expect(screen.getByText(/too large to match item by item/)).toBeTruthy();
    expect(screen.getByText(/\$\[0\] is the first one/)).toBeTruthy();
    expect(screen.getByText("Summary").nextElementSibling?.textContent).toBe(
      "2 lines added, 1 removed · 250 values changed, 1 added, 1 removed · diff cut off",
    );
  });

  it("shows how the change was found", async () => {
    fakeApi({ "GET /changes/3": () => json(change({})) });
    render(<ChangeView id="3" />);
    const summary = await screen.findByText("How this change was found");
    const facts = summary.closest("details")!;
    const fact = (label: string) =>
      within(facts).getByText(label, { selector: "dt" }).nextElementSibling?.textContent;
    expect(fact("Watched")).toBe("Whole JSON");
    expect(fact("Settings")).toBe("version 1 (both versions were made with it)");
    expect(fact("Compared")).toBe("canonical JSON (json-1)");
    expect(fact("Ignore rules")).toBe("JSONPath: $.time — removed 2 values now, 0 before");
    expect(fact("Letter case")).toBe("counts");
    expect(fact("Diff")).toBe("line by line and by JSON path");
    expect(
      screen.getAllByRole("link", { name: /2026/ }).map((link) => link.getAttribute("href")),
    ).toEqual(["/observations/4", "/observations/5"]);
    expect(screen.queryByText("Checked URL")).toBeNull();
    expect(screen.queryByText(/text cut at the configured size limit/)).toBeNull();
  });

  it("says when a text was cut or the URL has changed since", async () => {
    fakeApi({
      "GET /changes/3": () =>
        json(
          change({
            monitor_url: "https://example.com/new",
            diff_format: "unified-1",
            paths_added: null,
            paths_removed: null,
            paths_changed: null,
            json_diff: null,
            diff_truncated: true,
            current_observation: observation({
              extraction_mode: "html_css_selector",
              extraction_expression: "#price",
              match_count: 2,
              comparison_format: "text-1",
              text_truncated: true,
              ignore_case: true,
            }),
            previous_observation: observation({
              id: 4,
              extraction_mode: "html_css_selector",
              extraction_expression: "#price",
              match_count: 1,
            }),
          }),
        ),
    });
    render(<ChangeView id="3" />);
    const label = await screen.findByText("Checked URL");
    expect(label.nextElementSibling?.textContent).toBe(
      "https://example.com/api (the monitor’s URL was changed since)",
    );
    expect(screen.getAllByText(/text cut at the configured size limit/)).toHaveLength(1);
    const facts = screen.getByText("How this change was found").closest("details")!;
    const fact = (name: string) =>
      within(facts).getByText(name, { selector: "dt" }).nextElementSibling?.textContent;
    expect(fact("Watched")).toBe("CSS selector: #price — 1 → 2 matches");
    expect(fact("Compared")).toBe("page text after the standard clean-up (text-1)");
    expect(fact("Ignore rules")).toBe("none");
    expect(fact("Letter case")).toBe("ignored (compared in lower case)");
    expect(fact("Diff")).toBe(
      "line by line, changed words highlighted · cut off (too large to show in full)",
    );
  });

  it("keeps the line diff alone for page changes and old changes", async () => {
    fakeApi({
      "GET /changes/3": () =>
        json(
          change({
            diff_format: "unified-1",
            paths_added: null,
            paths_removed: null,
            paths_changed: null,
            json_diff: null,
          }),
        ),
    });
    render(<ChangeView id="3" />);
    expect(await screen.findByText("What changed")).toBeTruthy();
    expect(screen.queryByText("What changed in the data")).toBeNull();
    expect(screen.getByText("Summary").nextElementSibling?.textContent).toBe(
      "2 lines added, 1 removed · 2 parts ignored by rules",
    );
  });
});
