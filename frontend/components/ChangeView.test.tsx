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
