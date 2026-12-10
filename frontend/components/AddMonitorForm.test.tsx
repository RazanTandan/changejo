// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
  warnings: [],
};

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
