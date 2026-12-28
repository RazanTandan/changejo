// @vitest-environment jsdom
// Page text from monitored websites must always be shown as text, never as HTML.

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { DiffView } from "@/components/DiffView";
import { safeHref } from "@/components/MonitorDetail";
import { TextBlock } from "@/components/ui";

const HOSTILE = '<script>alert("x")</script><img src=x onerror="alert(1)"><b>bold</b>';

afterEach(cleanup);

describe("untrusted text", () => {
  it("TextBlock shows HTML as literal text", () => {
    const { container } = render(<TextBlock text={HOSTILE} label="Page text" />);
    expect(container.querySelector("script, img, b")).toBeNull();
    expect(screen.getByLabelText("Page text").textContent).toBe(HOSTILE);
  });

  it("DiffView shows HTML in added and removed lines as literal text", () => {
    const diff = `--- previous\n+++ current\n@@ -1 +1 @@\n-${HOSTILE}\n+${HOSTILE} v2`;
    const { container } = render(<DiffView diff={diff} />);
    expect(container.querySelector("script, img, b")).toBeNull();
    expect(container.textContent).toContain(HOSTILE);
  });

  it("DiffView labels changes for screen readers, not only with color", () => {
    const diff = "--- previous\n+++ current\n@@ -1 +1 @@\n-old line\n+new line";
    const { container } = render(<DiffView diff={diff} />);
    const removed = container.querySelector(".diff-removed");
    const added = container.querySelector(".diff-added");
    expect(removed?.textContent).toBe("−Removed: old line");
    expect(added?.textContent).toBe("+Added: new line");
  });

  it("DiffView highlights changed words, still as literal text", () => {
    const diff = `--- previous\n+++ current\n@@ -1 +1 @@\n-price <b>10</b> EUR\n+price <b>12</b> EUR ${HOSTILE}`;
    const { container } = render(<DiffView diff={diff} />);
    expect(container.querySelector("script, img, b")).toBeNull();
    const marks = [...container.querySelectorAll("mark.diff-word")].map((m) => m.textContent);
    expect(marks).toContain("10");
    expect(marks).toContain("12");
    expect(marks.join("")).toContain("onerror");
    expect(container.querySelector(".diff-added")?.textContent).toBe(
      `+Added: price <b>12</b> EUR ${HOSTILE}`,
    );
  });

  it("only http(s) URLs become links", () => {
    expect(safeHref("https://example.com")).toBe("https://example.com");
    expect(safeHref("HTTP://example.com")).toBe("HTTP://example.com");
    expect(safeHref("javascript:alert(1)")).toBeUndefined();
    expect(safeHref("data:text/html,<script>")).toBeUndefined();
    expect(safeHref(" https://example.com")).toBeUndefined();
  });
});
