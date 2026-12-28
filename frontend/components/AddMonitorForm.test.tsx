// @vitest-environment jsdom

import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AddMonitorForm } from "@/components/AddMonitorForm";
import { CONFIG, fakeApi, json, monitor } from "@/test-utils/fakeApi";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  push.mockReset();
});

const PREVIEW = {
  requested_url: "https://example.com/news",
  final_url: "https://example.com/news",
  redirect_count: 0,
  status_code: 200,
  content_type: "text/html",
  title: "Example News",
  text: "Latest headlines <script>x</script>",
  text_length: 35,
  text_preview_truncated: false,
  text_truncated_by_limit: false,
  content_hash: "abc",
  extraction_mode: "html_full_page",
  extraction_expression: null,
  match_count: null,
  warnings: [],
  ignore_rules: [],
  comparison_text: null,
  comparison_text_length: 35,
  ignore_case: false,
  raw_text: null,
  raw_text_length: 35,
};

const CSS_PREVIEW = {
  ...PREVIEW,
  text: "$10",
  text_length: 3,
  extraction_mode: "html_css_selector",
  extraction_expression: "#price",
  match_count: 1,
};

function chooseMode(label: string) {
  const select = screen.getByLabelText("What to watch") as HTMLSelectElement;
  const option = Array.from(select.options).find((o) => o.textContent === label);
  fireEvent.change(select, { target: { value: option?.value } });
}

function typeUrl(value: string) {
  fireEvent.change(screen.getByLabelText("URL"), { target: { value } });
}

describe("AddMonitorForm", () => {
  it("previews, suggests a name, and saves", async () => {
    const api = fakeApi({
      "GET /config": () => json(CONFIG),
      "POST /monitors/preview": () => json(PREVIEW),
      "POST /monitors": () => json(monitor({ id: 7 }), 201),
    });
    render(<AddMonitorForm />);
    expect(screen.queryByRole("button", { name: "Save monitor" })).toBeNull();

    typeUrl("  https://example.com/news ");
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(await screen.findByText("Latest headlines <script>x</script>")).toBeTruthy();
    expect((screen.getByLabelText("Name") as HTMLInputElement).value).toBe("Example News");

    fireEvent.click(screen.getByRole("button", { name: "Save monitor" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/monitors/7"));
    const saved = api.calls.find((c) => c.method === "POST" && c.path === "/monitors");
    expect(saved?.body).toEqual({
      url: "https://example.com/news",
      name: "Example News",
      check_interval_seconds: 3600,
    });
  });

  it("does not allow saving a URL the backend rejects", async () => {
    fakeApi({
      "GET /config": () => json(CONFIG),
      "POST /monitors/preview": () =>
        json({ detail: "This address is not allowed.", code: "blocked_destination" }, 422),
    });
    render(<AddMonitorForm />);
    typeUrl("http://127.0.0.1/");
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(await screen.findByText(/This address is not allowed/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Save monitor" })).toBeNull();
  });

  it("allows saving when the site was unreachable, so it can be retried later", async () => {
    fakeApi({
      "GET /config": () => json(CONFIG),
      "POST /monitors/preview": () => json({ detail: "Timed out.", code: "timeout" }, 502),
    });
    render(<AddMonitorForm />);
    typeUrl("https://slow.example.com/");
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(await screen.findByText(/Timed out/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Save monitor" })).toBeTruthy();
  });

  it("asks for a new preview after the URL is edited", async () => {
    fakeApi({
      "GET /config": () => json(CONFIG),
      "POST /monitors/preview": () => json(PREVIEW),
    });
    render(<AddMonitorForm />);
    typeUrl("https://example.com/news");
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    await screen.findByRole("button", { name: "Save monitor" });
    typeUrl("https://example.com/other");
    expect(screen.queryByRole("button", { name: "Save monitor" })).toBeNull();
    expect(screen.getByText(/URL changed since the preview/)).toBeTruthy();
  });

  it("shows field errors from the backend next to the field", async () => {
    fakeApi({
      "GET /config": () => json(CONFIG),
      "POST /monitors/preview": () => json(PREVIEW),
      "POST /monitors": () =>
        json(
          {
            detail: "Invalid request.",
            code: "validation_error",
            errors: [{ field: "name", message: "Name is too long." }],
          },
          422,
        ),
    });
    render(<AddMonitorForm />);
    typeUrl("https://example.com/news");
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    fireEvent.click(await screen.findByRole("button", { name: "Save monitor" }));
    expect(await screen.findByText("Name is too long.")).toBeTruthy();
    expect(screen.getByLabelText("Name").getAttribute("aria-invalid")).toBe("true");
    expect(push).not.toHaveBeenCalled();
  });
});

describe("AddMonitorForm errors without a matching field", () => {
  it("still shows a field error for a field the form has no input for", async () => {
    fakeApi({
      "GET /config": () => json(CONFIG),
      "POST /monitors/preview": () => json(PREVIEW),
      "POST /monitors": () =>
        json(
          {
            detail: "Invalid request",
            code: "validation_error",
            errors: [{ field: "url", message: "URL is too long." }],
          },
          422,
        ),
    });
    render(<AddMonitorForm />);
    typeUrl("https://example.com/news");
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    fireEvent.click(await screen.findByRole("button", { name: "Save monitor" }));
    expect(await screen.findByText(/URL is too long\./)).toBeTruthy();
  });
});

describe("AddMonitorForm: watching part of a page", () => {
  it("previews and saves a CSS selector", async () => {
    const api = fakeApi({
      "GET /config": () => json(CONFIG),
      "POST /monitors/preview": () => json(CSS_PREVIEW),
      "POST /monitors": () => json(monitor({ id: 8 }), 201),
    });
    render(<AddMonitorForm />);
    typeUrl("https://example.com/news");
    await screen.findByLabelText("What to watch");
    chooseMode("Part of the page (CSS selector)");
    const preview = screen.getByRole("button", { name: "Preview" }) as HTMLButtonElement;
    expect(preview.disabled).toBe(true); // a selector is needed first

    fireEvent.change(screen.getByLabelText("CSS selector"), { target: { value: "  #price " } });
    fireEvent.click(preview);
    expect(await screen.findByText("CSS selector: #price")).toBeTruthy();
    expect(screen.getByText("Matches").nextElementSibling?.textContent).toBe("1");
    const previewed = api.calls.find((c) => c.path === "/monitors/preview");
    expect(previewed?.body).toEqual({
      url: "https://example.com/news",
      extraction_mode: "html_css_selector",
      extraction_expression: "#price",
    });

    fireEvent.click(screen.getByRole("button", { name: "Save monitor" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/monitors/8"));
    const saved = api.calls.find((c) => c.method === "POST" && c.path === "/monitors");
    expect(saved?.body).toEqual({
      url: "https://example.com/news",
      name: "Example News",
      check_interval_seconds: 3600,
      extraction_mode: "html_css_selector",
      extraction_expression: "#price",
    });
  });

  it("asks for a new preview after the selector is edited", async () => {
    fakeApi({
      "GET /config": () => json(CONFIG),
      "POST /monitors/preview": () => json(CSS_PREVIEW),
    });
    render(<AddMonitorForm />);
    typeUrl("https://example.com/news");
    await screen.findByLabelText("What to watch");
    chooseMode("Part of the page (CSS selector)");
    fireEvent.change(screen.getByLabelText("CSS selector"), { target: { value: "#price" } });
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    await screen.findByRole("button", { name: "Save monitor" });

    fireEvent.change(screen.getByLabelText("CSS selector"), { target: { value: "#total" } });
    expect(screen.queryByRole("button", { name: "Save monitor" })).toBeNull();
    expect(screen.getByText(/What to watch changed since the preview/)).toBeTruthy();
  });

  it("does not allow saving an invalid expression", async () => {
    fakeApi({
      "GET /config": () => json(CONFIG),
      "POST /monitors/preview": () =>
        json(
          { detail: "This is not a valid XPath 1.0 expression.", code: "invalid_expression" },
          422,
        ),
    });
    render(<AddMonitorForm />);
    typeUrl("https://example.com/news");
    await screen.findByLabelText("What to watch");
    chooseMode("Part of the page (XPath)");
    fireEvent.change(screen.getByLabelText("XPath"), { target: { value: "//p[" } });
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(await screen.findByText(/not a valid XPath 1.0 expression/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Save monitor" })).toBeNull();
  });

  it("hides the choice when the backend only supports the whole page", async () => {
    const api = fakeApi({
      "GET /config": () => json({ ...CONFIG, extraction_modes: ["html_full_page"] }),
    });
    render(<AddMonitorForm />);
    await waitFor(() => expect(api.fetch).toHaveBeenCalled());
    await act(async () => {}); // let the config response arrive
    expect(screen.queryByLabelText("What to watch")).toBeNull();
  });
});

describe("AddMonitorForm: watching JSON", () => {
  const JSON_PREVIEW = {
    ...PREVIEW,
    requested_url: "https://api.example.com/releases",
    final_url: "https://api.example.com/releases",
    content_type: "application/json",
    title: null,
    text: '"2.4.1"',
    text_length: 7,
    extraction_mode: "json_path",
    extraction_expression: "$.version",
    match_count: 1,
  };

  it("previews and saves a JSONPath", async () => {
    const api = fakeApi({
      "GET /config": () => json(CONFIG),
      "POST /monitors/preview": () => json(JSON_PREVIEW),
      "POST /monitors": () => json(monitor({ id: 9 }), 201),
    });
    render(<AddMonitorForm />);
    typeUrl("https://api.example.com/releases");
    await screen.findByLabelText("What to watch");
    chooseMode("JSON values (JSONPath)");
    expect(screen.getByText("$.items[?@.price < 10].name")).toBeTruthy();
    expect(screen.getByText(/RFC 9535/)).toBeTruthy();
    expect(screen.queryByText(/View page source/)).toBeNull();

    fireEvent.change(screen.getByLabelText("JSONPath"), { target: { value: " $.version " } });
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(await screen.findByText("JSONPath: $.version")).toBeTruthy();
    expect(screen.queryByText("Page title")).toBeNull(); // JSON has no title
    expect(screen.getByLabelText("Extracted JSON").textContent).toBe('"2.4.1"');

    fireEvent.click(screen.getByRole("button", { name: "Save monitor" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/monitors/9"));
    const saved = api.calls.find((c) => c.method === "POST" && c.path === "/monitors");
    expect(saved?.body).toEqual({
      url: "https://api.example.com/releases",
      name: "api.example.com", // no title: the host is suggested
      check_interval_seconds: 3600,
      extraction_mode: "json_path",
      extraction_expression: "$.version",
    });
  });

  it("saves the whole JSON without an expression", async () => {
    const api = fakeApi({
      "GET /config": () => json(CONFIG),
      "POST /monitors/preview": () =>
        json({
          ...JSON_PREVIEW,
          text: '{\n  "version": "2.4.1"\n}',
          extraction_mode: "json_full",
          extraction_expression: null,
          match_count: null,
        }),
      "POST /monitors": () => json(monitor({ id: 10 }), 201),
    });
    render(<AddMonitorForm />);
    typeUrl("https://api.example.com/releases");
    await screen.findByLabelText("What to watch");
    chooseMode("JSON values (JSONPath)");
    fireEvent.change(screen.getByLabelText("JSONPath"), { target: { value: "$.version" } });
    chooseMode("Whole JSON");
    expect(screen.queryByLabelText("JSONPath")).toBeNull();
    expect(screen.getByText(/order of keys and the spacing never count/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(await screen.findByText("Whole JSON")).toBeTruthy();
    const previewed = api.calls.find((c) => c.path === "/monitors/preview");
    expect(previewed?.body).toEqual({
      url: "https://api.example.com/releases",
      extraction_mode: "json_full",
    });
    fireEvent.click(screen.getByRole("button", { name: "Save monitor" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/monitors/10"));
    const saved = api.calls.find((c) => c.method === "POST" && c.path === "/monitors");
    expect(saved?.body).toMatchObject({ extraction_mode: "json_full" });
    expect(saved?.body).not.toHaveProperty("extraction_expression");
  });
});
