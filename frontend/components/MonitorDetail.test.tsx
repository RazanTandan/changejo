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
    await screen.findByRole("button", { name: "Edit" });
    const dialogs = Array.from(document.querySelectorAll("dialog"));
    expect(dialogs).toHaveLength(2);
    const names = dialogs.map(
      (d) => document.getElementById(d.getAttribute("aria-labelledby") ?? "")?.textContent,
    );
    expect(names).toEqual(["Delete this monitor?", "Change the URL and start a new baseline?"]);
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
