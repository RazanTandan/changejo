// @vitest-environment jsdom

import { cleanup, render, screen } from "@testing-library/react";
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
