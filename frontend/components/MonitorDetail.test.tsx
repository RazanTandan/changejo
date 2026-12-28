// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import { MonitorDetail } from "@/components/MonitorDetail";
import { CONFIG, fakeApi, json, monitor, page } from "@/test-utils/fakeApi";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

beforeAll(() => {
  // jsdom does not implement modal dialogs; emulate the open/close state.
  const proto = HTMLDialogElement.prototype;
  proto.showModal ??= function (this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  proto.close ??= function (this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  push.mockReset();
});

function routes(extra: Record<string, () => Response> = {}) {
  return fakeApi({
    "GET /config": () => json(CONFIG),
    "GET /monitors/1": () => json(monitor()),
    "GET /monitors/1/changes": () => json(page([])),
    "GET /monitors/1/checks": () => json(page([])),
    "GET /monitors/1/observations": () => json(page([])),
    ...extra,
  });
}

async function openComparisonSettings() {
  fireEvent.click(await screen.findByText("Comparison settings"));
  // The card's content appears with the details element's "toggle" event.
  await screen.findByRole("heading", { name: "What is watched" });
}

describe("MonitorDetail", () => {
  it("rejects ids that are not positive integers without calling the API", () => {
    const api = routes();
    render(<MonitorDetail id="../config" />);
    expect(screen.getByText("Monitor not found")).toBeTruthy();
    expect(api.fetch).not.toHaveBeenCalled();
  });

  it("deletes only after the user confirms", async () => {
    const api = routes({ "DELETE /monitors/1": () => new Response(null, { status: 204 }) });
    render(<MonitorDetail id="1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    expect(await screen.findByText("Delete this monitor?")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(api.calls.some((c) => c.method === "DELETE")).toBe(false);

    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete monitor" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/"));
    expect(api.calls.filter((c) => c.method === "DELETE").map((c) => c.path)).toEqual([
      "/monitors/1",
    ]);
  });

  it("does not link to a non-web URL", async () => {
    routes({ "GET /monitors/1": () => json(monitor({ url: "javascript:alert(1)" })) });
    render(<MonitorDetail id="1" />);
    expect((await screen.findAllByText("javascript:alert(1)")).length).toBeGreaterThan(0);
    expect(document.querySelector('a[href^="javascript"]')).toBeNull();
  });
});

describe("MonitorDetail refresh", () => {
  it("keeps an open edit form when a background refresh fails", async () => {
    let fail = false;
    routes({
      "GET /monitors/1": () =>
        fail ? json({ detail: "Backend unavailable" }, 502) : json(monitor()),
    });
    render(<MonitorDetail id="1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Draft name" } });

    fail = true;
    document.dispatchEvent(new Event("visibilitychange"));
    expect(await screen.findByText(/Could not refresh/)).toBeTruthy();
    expect((screen.getByLabelText("Name") as HTMLInputElement).value).toBe("Draft name");
  });

  it("shows 'not found' when the monitor was deleted elsewhere", async () => {
    let deleted = false;
    routes({
      "GET /monitors/1": () =>
        deleted ? json({ detail: "Some other wording", code: "not_found" }, 404) : json(monitor()),
    });
    render(<MonitorDetail id="1" />);
    await screen.findByRole("button", { name: "Edit" });
    deleted = true;
    document.dispatchEvent(new Event("visibilitychange"));
    expect(await screen.findByText("Monitor not found")).toBeTruthy();
  });
});

describe("MonitorDetail dialogs", () => {
  it("gives each confirmation dialog its own accessible name", async () => {
    routes();
    render(<MonitorDetail id="1" />);
    await openComparisonSettings();
    const dialogs = Array.from(document.querySelectorAll("dialog"));
    expect(dialogs).toHaveLength(4);
    const names = dialogs.map(
      (d) => document.getElementById(d.getAttribute("aria-labelledby") ?? "")?.textContent,
    );
    expect(names.sort()).toEqual([
      "Change the URL and start a new baseline?",
      "Delete this monitor?",
      "Save the comparison settings and start a new baseline?",
      "Watch something else and start a new baseline?",
    ]);
  });

  it("can be reopened after the browser closes the dialog by itself", async () => {
    routes();
    render(<MonitorDetail id="1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    const dialog = screen.getByText("Delete this monitor?").closest("dialog")!;
    expect(dialog.open).toBe(true);
    dialog.close(); // the browser closing it natively
    fireEvent(dialog, new Event("close"));
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(dialog.open).toBe(true));
  });
});

describe("MonitorDetail: what is watched", () => {
  const cssMonitor = monitor({
    extraction_mode: "html_css_selector",
    extraction_expression: "#price",
  });

  function selectOption(label: string, option: string) {
    const select = screen.getByLabelText(label) as HTMLSelectElement;
    const value = Array.from(select.options).find((o) => o.textContent === option)?.value;
    fireEvent.change(select, { target: { value } });
  }

  it("shows what the monitor watches", async () => {
    routes({ "GET /monitors/1": () => json(cssMonitor) });
    render(<MonitorDetail id="1" />);
    const label = await screen.findByText("Watching");
    expect(label.nextElementSibling?.textContent).toBe("CSS selector: #price");
  });

  it("changes what is watched only after confirming the new baseline", async () => {
    const api = routes({ "PATCH /monitors/1": () => json(monitor()) });
    render(<MonitorDetail id="1" />);
    await openComparisonSettings();
    const change = screen.getByRole("button", { name: "Change what is watched…" });
    expect((change as HTMLButtonElement).disabled).toBe(true); // nothing changed yet

    selectOption("What to watch", "Part of the page (XPath)");
    fireEvent.change(screen.getByLabelText("XPath"), { target: { value: " //h1 " } });
    fireEvent.click(change);
    expect(await screen.findByText("Watch something else and start a new baseline?")).toBeTruthy();
    expect(api.calls.some((c) => c.method === "PATCH")).toBe(false);

    fireEvent.click(screen.getByRole("button", { name: "Change what is watched" }));
    expect(await screen.findByText(/A new baseline will be taken/)).toBeTruthy();
    const patched = api.calls.find((c) => c.method === "PATCH");
    expect(patched?.body).toEqual({ extraction_mode: "html_xpath", extraction_expression: "//h1" });
  });

  it("previews the new settings on the monitor's URL", async () => {
    const api = routes({
      "POST /monitors/preview": () =>
        json({
          requested_url: "https://example.com/news",
          final_url: "https://example.com/news",
          redirect_count: 0,
          status_code: 200,
          content_type: "text/html",
          title: "News",
          text: "Headline",
          text_length: 8,
          text_preview_truncated: false,
          text_truncated_by_limit: false,
          content_hash: "h",
          extraction_mode: "html_css_selector",
          extraction_expression: "h1",
          match_count: 1,
          warnings: [],
          ignore_rules: [],
          comparison_text: null,
          comparison_text_length: 8,
          ignore_case: false,
          raw_text: null,
          raw_text_length: 8,
        }),
    });
    render(<MonitorDetail id="1" />);
    await openComparisonSettings();
    selectOption("What to watch", "Part of the page (CSS selector)");
    fireEvent.change(screen.getByLabelText("CSS selector"), { target: { value: "h1" } });
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(await screen.findByText("Headline")).toBeTruthy();
    expect(api.calls.find((c) => c.path === "/monitors/preview")?.body).toEqual({
      url: "https://example.com/news",
      extraction_mode: "html_css_selector",
      extraction_expression: "h1",
      ignore_rules: [],
    });
  });

  it("goes back to the whole page without sending an expression", async () => {
    const api = routes({
      "GET /monitors/1": () => json(cssMonitor),
      "PATCH /monitors/1": () => json(monitor()),
    });
    render(<MonitorDetail id="1" />);
    await openComparisonSettings();
    selectOption("What to watch", "Whole page");
    fireEvent.click(screen.getByRole("button", { name: "Change what is watched…" }));
    fireEvent.click(await screen.findByRole("button", { name: "Change what is watched" }));
    await waitFor(() => expect(api.calls.some((c) => c.method === "PATCH")).toBe(true));
    expect(api.calls.find((c) => c.method === "PATCH")?.body).toEqual({
      extraction_mode: "html_full_page",
    });
  });
});

describe("MonitorDetail: retries and conditional requests", () => {
  const run = (overrides: Record<string, unknown>) => ({
    id: 1,
    monitor_id: 1,
    started_at: "2026-12-10T12:00:00Z",
    finished_at: "2026-12-10T12:00:01Z",
    status: "failed",
    http_status_code: null,
    duration_ms: 1000,
    error_code: null,
    error_message: null,
    observation_id: null,
    attempt: 1,
    not_modified: false,
    retry_after_seconds: null,
    retry_at: null,
    failure_category: null,
    temporary_failure: null,
    settings_version: null,
    baseline_reason: null,
    ...overrides,
  });

  it("shows a pending retry instead of the next check", async () => {
    routes({
      "GET /monitors/1": () =>
        json(monitor({ last_status: "failed", last_error: "Timed out", retry_attempt: 1 })),
    });
    render(<MonitorDetail id="1" />);
    expect(await screen.findByText("Next retry")).toBeTruthy();
    expect(await screen.findByText(/retry 1 of 2 after a temporary failure/)).toBeTruthy();
    expect(screen.getByText(/This looks temporary, so it is retried automatically/)).toBeTruthy();
    expect(screen.queryByText("Next check")).toBeNull();
  });

  it("does not promise a retry after a permanent failure", async () => {
    routes({
      "GET /monitors/1": () =>
        json(monitor({ last_status: "failed", last_error: "HTTP 404", retry_attempt: 0 })),
    });
    render(<MonitorDetail id="1" />);
    expect(await screen.findByText(/The last check failed/)).toBeTruthy();
    expect(screen.getByText("Next check")).toBeTruthy();
    expect(screen.queryByText(/retried automatically/)).toBeNull();
  });

  it("explains each attempt in the check history", async () => {
    routes({
      "GET /monitors/1/checks": () =>
        json(
          page([
            run({
              id: 3,
              attempt: 2,
              error_code: "http_error",
              error_message: "The website returned HTTP 429",
              http_status_code: 429,
              failure_category: "rate_limited",
              temporary_failure: true,
              retry_after_seconds: 600,
              retry_at: "2026-12-10T12:10:00Z",
            }),
            run({
              id: 2,
              error_code: "http_error",
              error_message: "The website returned HTTP 404",
              http_status_code: 404,
              failure_category: "client_error",
              temporary_failure: false,
            }),
            run({
              id: 1,
              status: "unchanged",
              http_status_code: 304,
              not_modified: true,
              observation_id: 5,
            }),
          ]),
        ),
    });
    render(<MonitorDetail id="1" />);
    fireEvent.click(await screen.findByRole("tab", { name: "Check history" }));
    expect(await screen.findByText("Retry 1")).toBeTruthy();
    expect(screen.getByText(/Too many requests/)).toBeTruthy();
    expect(screen.getByText(/the website asked to wait 600 s/)).toBeTruthy();
    expect(screen.getByText(/Page not available/)).toBeTruthy();
    expect(screen.getByText(/Not retried: this kind of problem/)).toBeTruthy();
    expect(screen.getByRole("link", { name: /Not modified \(HTTP 304\)/ })).toBeTruthy();
  });
});

describe("MonitorDetail: ignore rules", () => {
  const rules = [{ kind: "css", expression: ".date" }];

  it("lists the monitor's ignore rules", async () => {
    routes({ "GET /monitors/1": () => json(monitor({ ignore_rules: rules })) });
    render(<MonitorDetail id="1" />);
    const label = await screen.findByText("Ignoring");
    expect(label.nextElementSibling?.textContent).toBe("CSS selector: .date");
  });

  it("does not show the row without rules", async () => {
    routes();
    render(<MonitorDetail id="1" />);
    await screen.findByText("Watching");
    expect(screen.queryByText("Ignoring")).toBeNull();
  });

  it("saves new rules with one PATCH after confirming", async () => {
    const api = routes({ "PATCH /monitors/1": () => json(monitor({ ignore_rules: rules })) });
    render(<MonitorDetail id="1" />);
    await openComparisonSettings();
    fireEvent.change(screen.getByLabelText("Add a rule"), { target: { value: ".date" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    fireEvent.click(screen.getByRole("button", { name: "Save comparison settings…" }));
    fireEvent.click(await screen.findByRole("button", { name: "Save comparison settings" }));
    expect(await screen.findByText(/Comparison settings saved/)).toBeTruthy();
    const patches = api.calls.filter((c) => c.method === "PATCH");
    expect(patches.map((c) => c.body)).toEqual([{ ignore_rules: rules, ignore_case: false }]);
  });

  it("previews a new selection with the current rules when they fit", async () => {
    const api = routes({ "GET /monitors/1": () => json(monitor({ ignore_rules: rules })) });
    render(<MonitorDetail id="1" />);
    await openComparisonSettings();
    fireEvent.click(await screen.findByRole("button", { name: "Preview" }));
    await waitFor(() => expect(api.calls.some((c) => c.path === "/monitors/preview")).toBe(true));
    expect(api.calls.find((c) => c.path === "/monitors/preview")?.body).toEqual({
      url: "https://example.com/news",
      extraction_mode: "html_full_page",
      ignore_rules: rules,
    });
  });

  it("warns that HTML rules must go before switching to JSON", async () => {
    routes({ "GET /monitors/1": () => json(monitor({ ignore_rules: rules })) });
    render(<MonitorDetail id="1" />);
    await openComparisonSettings();
    expect(screen.queryByText(/The current ignore rules are for HTML/)).toBeNull();
    const select = (await screen.findByLabelText("What to watch")) as HTMLSelectElement;
    fireEvent.change(select, { target: { value: "json_full" } });
    expect(screen.getByText(/The current ignore rules are for HTML/)).toBeTruthy();
  });
});

describe("MonitorDetail: letter case", () => {
  it("shows when letter case is ignored", async () => {
    routes({ "GET /monitors/1": () => json(monitor({ ignore_case: true })) });
    render(<MonitorDetail id="1" />);
    const label = await screen.findByText("Letter case");
    expect(label.nextElementSibling?.textContent).toBe("ignored (“Sold out” = “SOLD OUT”)");
  });

  it("does not show the row by default", async () => {
    routes();
    render(<MonitorDetail id="1" />);
    await screen.findByText("Watching");
    expect(screen.queryByText("Letter case")).toBeNull();
  });

  it("saves the option with one PATCH after confirming", async () => {
    const api = routes({ "PATCH /monitors/1": () => json(monitor({ ignore_case: true })) });
    render(<MonitorDetail id="1" />);
    await openComparisonSettings();
    fireEvent.click(screen.getByLabelText("Ignore letter case"));
    fireEvent.click(screen.getByRole("button", { name: "Save comparison settings…" }));
    fireEvent.click(await screen.findByRole("button", { name: "Save comparison settings" }));
    expect(await screen.findByText(/Comparison settings saved/)).toBeTruthy();
    expect(api.calls.filter((c) => c.method === "PATCH").map((c) => c.body)).toEqual([
      { ignore_rules: [], ignore_case: true },
    ]);
  });

  it("previews a new selection with the option, and warns before switching to JSON", async () => {
    const api = routes({ "GET /monitors/1": () => json(monitor({ ignore_case: true })) });
    render(<MonitorDetail id="1" />);
    await openComparisonSettings();
    fireEvent.click(await screen.findByRole("button", { name: "Preview" }));
    await waitFor(() => expect(api.calls.some((c) => c.path === "/monitors/preview")).toBe(true));
    expect(api.calls.find((c) => c.path === "/monitors/preview")?.body).toEqual({
      url: "https://example.com/news",
      extraction_mode: "html_full_page",
      ignore_rules: [],
      ignore_case: true,
    });
    expect(screen.queryByText(/only works for web pages/)).toBeNull();
    const select = (await screen.findByLabelText("What to watch")) as HTMLSelectElement;
    fireEvent.change(select, { target: { value: "json_full" } });
    expect(screen.getByText(/only works for web pages/)).toBeTruthy();
  });
});

describe("MonitorDetail: comparison settings and settings history", () => {
  const checkRun = (overrides: Record<string, unknown>) => ({
    id: 1,
    monitor_id: 1,
    started_at: "2026-12-10T12:00:00Z",
    finished_at: "2026-12-10T12:00:01Z",
    status: "baseline",
    http_status_code: 200,
    duration_ms: 1000,
    error_code: null,
    error_message: null,
    observation_id: 5,
    attempt: 1,
    not_modified: false,
    retry_after_seconds: null,
    retry_at: null,
    failure_category: null,
    temporary_failure: null,
    settings_version: 1,
    baseline_reason: "first_check",
    ...overrides,
  });

  it("keeps the comparison settings collapsed, with a summary", async () => {
    routes({
      "GET /monitors/1": () =>
        json(monitor({ settings_version: 3, ignore_rules: [{ kind: "css", expression: ".a" }] })),
    });
    render(<MonitorDetail id="1" />);
    const title = await screen.findByText("Comparison settings");
    expect(title.closest("details")?.open).toBe(false);
    expect(title.nextElementSibling?.textContent).toBe("version 3 · Whole page · 1 ignore rule");
    expect(screen.queryByRole("heading", { name: "What is watched" })).toBeNull();
    expect(screen.queryByLabelText("Add a rule")).toBeNull();

    await openComparisonSettings();
    expect(screen.getByRole("heading", { name: "Ignore rules" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Normalization" })).toBeTruthy();
    expect(screen.getByText("The standard clean-up (always on)")).toBeTruthy();
    expect(screen.getByText(/Accented letters written in two ways/)).toBeTruthy();
  });

  it("explains canonical JSON for JSON monitors", async () => {
    routes({ "GET /monitors/1": () => json(monitor({ extraction_mode: "json_full" })) });
    render(<MonitorDetail id="1" />);
    await openComparisonSettings();
    expect(screen.getByText(/JSON is compared as/).textContent).toContain("canonical JSON");
    expect(screen.queryByText(/Accented letters/)).toBeNull();
  });

  it("leaves only name, schedule and URL in the Edit panel", async () => {
    routes();
    render(<MonitorDetail id="1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    expect(screen.getByLabelText("Name")).toBeTruthy();
    expect(screen.getByLabelText("New URL")).toBeTruthy();
    expect(screen.queryByLabelText("What to watch")).toBeNull();
    expect(screen.queryByLabelText("Add a rule")).toBeNull();
  });

  it("says why a check saved a baseline", async () => {
    routes({
      "POST /monitors/1/check": () =>
        json(checkRun({ settings_version: 2, baseline_reason: "new_settings" })),
    });
    render(<MonitorDetail id="1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Check now" }));
    expect(
      await screen.findByText("Check finished: baseline saved (new settings (version 2)).", {
        exact: false,
      }),
    ).toBeTruthy();
  });

  it("shows the settings version and baseline reason in the check history", async () => {
    routes({
      "GET /monitors/1/checks": () =>
        json(
          page([
            checkRun({ id: 3, settings_version: 2, baseline_reason: "new_settings" }),
            checkRun({ id: 2, status: "unchanged", baseline_reason: null }),
            checkRun({
              id: 1,
              status: "failed",
              observation_id: null,
              settings_version: null,
              baseline_reason: null,
              error_code: "http_error",
              error_message: "The website returned HTTP 404",
              failure_category: "client_error",
            }),
          ]),
        ),
    });
    render(<MonitorDetail id="1" />);
    fireEvent.click(await screen.findByRole("tab", { name: "Check history" }));
    const rows = await screen.findAllByRole("row");
    const cells = rows.slice(1).map((row) => row.textContent);
    expect(cells[0]).toContain("new settings (version 2)");
    expect(cells[0]).toContain("settings v2");
    expect(cells[1]).toContain("settings v1");
    expect(cells[1]).not.toContain("first check");
    expect(cells[2]).not.toContain("settings v");
  });

  it("lists the settings versions, newest first", async () => {
    routes({
      "GET /monitors/1": () => json(monitor({ settings_version: 2 })),
      "GET /monitors/1/settings-versions": () =>
        json(
          page([
            {
              version: 2,
              created_at: "2026-12-11T10:00:00Z",
              extraction_mode: "html_css_selector",
              extraction_expression: "#price",
              ignore_rules: [{ kind: "css", expression: ".date" }],
              ignore_case: true,
              saved_versions: 1,
            },
            {
              version: 1,
              created_at: "2026-12-10T10:00:00Z",
              extraction_mode: "html_full_page",
              extraction_expression: null,
              ignore_rules: [],
              ignore_case: false,
              saved_versions: 4,
            },
          ]),
        ),
    });
    render(<MonitorDetail id="1" />);
    fireEvent.click(await screen.findByRole("tab", { name: "Settings" }));
    const items = await screen.findAllByText(/^Version \d$/);
    expect(items.map((item) => item.textContent)).toEqual(["Version 2", "Version 1"]);
    const [newest, oldest] = items.map((item) => item.closest("li")!.textContent);
    expect(newest).toContain("current");
    expect(newest).toContain("1 saved version");
    expect(newest).toContain("CSS selector: #price");
    expect(newest).toContain("CSS selector: .date");
    expect(newest).toContain("Letter caseignored");
    expect(oldest).not.toContain("current");
    expect(oldest).toContain("4 saved versions");
    expect(oldest).toContain("Ignoringnothing");
  });

  it("names the settings version of each saved version", async () => {
    routes({
      "GET /monitors/1": () => json(monitor({ url_revision: 2, settings_version: 2 })),
      "GET /monitors/1/observations": () =>
        json(
          page([
            {
              id: 5,
              monitor_id: 1,
              url_revision: 1,
              fetched_at: "2026-12-10T12:00:00Z",
              requested_url: "https://example.com/news",
              final_url: "https://example.com/news",
              http_status_code: 200,
              content_type: "text/html",
              content_hash: "h",
              text_length: 10,
              text_truncated: false,
              response_bytes: 100,
              extractor_version: "1",
              extraction_mode: "html_full_page",
              extraction_expression: null,
              match_count: null,
              settings_version: 1,
              comparison_format: "text-1",
            },
          ]),
        ),
    });
    render(<MonitorDetail id="1" />);
    fireEvent.click(await screen.findByRole("tab", { name: "Saved versions" }));
    expect(await screen.findByText(/settings v1 · older settings/)).toBeTruthy();
  });
});
