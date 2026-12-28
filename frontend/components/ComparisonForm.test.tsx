// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import { ComparisonForm, type ComparisonSettings } from "@/components/ComparisonForm";
import { fakeApi, json, monitor } from "@/test-utils/fakeApi";
import type { IgnoreRule, Monitor } from "@/types/api";

beforeAll(() => {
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
});

const DATE_RULE: IgnoreRule = { kind: "css", expression: ".date" };

function setup(overrides: Record<string, unknown> = {}) {
  const onSave = vi.fn((settings: ComparisonSettings) => {
    void settings;
    return Promise.resolve();
  });
  const m = monitor(overrides) as unknown as Monitor;
  render(<ComparisonForm monitor={m} busy={false} onSave={onSave} />);
  return onSave;
}

function addRule(expression: string, kind?: string) {
  if (kind) fireEvent.change(screen.getByLabelText("Kind of rule"), { target: { value: kind } });
  fireEvent.change(screen.getByLabelText("Add a rule"), { target: { value: expression } });
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
}

const save = () =>
  screen.getByRole("button", { name: "Save comparison settings…" }) as HTMLButtonElement;
const caseBox = () => screen.getByLabelText("Ignore letter case") as HTMLInputElement;

const PREVIEW = {
  requested_url: "https://example.com/news",
  final_url: "https://example.com/news",
  redirect_count: 0,
  status_code: 200,
  content_type: "text/html",
  title: "News",
  text: "Headline\n\n<b>28 Dec</b>",
  text_length: 22,
  text_preview_truncated: false,
  text_truncated_by_limit: false,
  content_hash: "h",
  extraction_mode: "html_css_selector",
  extraction_expression: "main",
  match_count: 1,
  ignore_rules: [],
  ignore_case: false,
  comparison_text: null,
  comparison_text_length: 22,
  raw_text: null,
  raw_text_length: 22,
  warnings: [],
};

describe("ComparisonForm", () => {
  it("adds and removes rules, and saves only after confirming", async () => {
    const onSave = setup();
    expect(screen.getByText("No ignore rules: everything watched is compared.")).toBeTruthy();
    expect(save().disabled).toBe(true); // nothing changed yet

    addRule("  .date  ");
    addRule("//footer", "xpath");
    const list = screen.getByRole("list", { name: "Ignore rules" });
    expect(Array.from(list.querySelectorAll("li span")).map((s) => s.textContent)).toEqual([
      "CSS selector: .date",
      "XPath: //footer",
    ]);

    fireEvent.click(screen.getByRole("button", { name: "Remove ignore rule 2: XPath: //footer" }));
    expect(list.querySelectorAll("li")).toHaveLength(1);

    fireEvent.click(save());
    expect(
      await screen.findByText("Save the comparison settings and start a new baseline?"),
    ).toBeTruthy();
    expect(screen.getByText(/1 ignore rule will apply. Letter case will count./)).toBeTruthy();
    expect(onSave).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Save comparison settings" }));
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith({ ignore_rules: [DATE_RULE], ignore_case: false }),
    );
  });

  it("refuses a duplicate and an empty rule", () => {
    setup({ ignore_rules: [DATE_RULE] });
    const add = screen.getByRole("button", { name: "Add" }) as HTMLButtonElement;
    expect(add.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Add a rule"), { target: { value: ".date" } });
    expect(add.disabled).toBe(true);
    expect(screen.getByText("This rule is already in the list.")).toBeTruthy();
    // The same expression as another kind is a different rule.
    fireEvent.change(screen.getByLabelText("Kind of rule"), { target: { value: "xpath" } });
    expect(add.disabled).toBe(false);
  });

  it("stops at the maximum number of rules", () => {
    const rules = Array.from({ length: 20 }, (_, i) => ({ kind: "css", expression: `.r${i}` }));
    setup({ ignore_rules: rules });
    fireEvent.change(screen.getByLabelText("Add a rule"), { target: { value: ".more" } });
    expect((screen.getByRole("button", { name: "Add" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/at most 20 ignore rules/)).toBeTruthy();
  });

  it("adds with Enter instead of saving", () => {
    const onSave = setup();
    const input = screen.getByLabelText("Add a rule");
    fireEvent.change(input, { target: { value: ".ad" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.getByText("CSS selector: .ad")).toBeTruthy();
    expect(onSave).not.toHaveBeenCalled();
    expect(document.querySelector("dialog[open]")).toBeNull();
  });

  it("offers only JSONPath rules for JSON monitors", () => {
    setup({ extraction_mode: "json_full" });
    expect(screen.queryByLabelText("Kind of rule")).toBeNull();
    addRule("$.updated_at");
    expect(screen.getByText("JSONPath: $.updated_at")).toBeTruthy();
  });

  it("can undo unsaved changes", () => {
    setup({ ignore_rules: [DATE_RULE] });
    fireEvent.click(screen.getByRole("button", { name: /Remove ignore rule 1/ }));
    expect(screen.getByText("No ignore rules: everything watched is compared.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Undo changes" }));
    expect(screen.getByText("CSS selector: .date")).toBeTruthy();
    expect(save().disabled).toBe(true);
  });

  it("previews the draft rules and shows what each removed and the compared text", async () => {
    const api = fakeApi({
      "POST /monitors/preview": () =>
        json({
          ...PREVIEW,
          ignore_rules: [
            { kind: "css", expression: ".date", match_count: 1 },
            { kind: "css", expression: ".gone", match_count: 0 },
          ],
          comparison_text: "Headline",
          comparison_text_length: 8,
          warnings: ["Ignore rule 2 (CSS selector: .gone) matches nothing inside what is watched."],
        }),
    });
    setup({ extraction_mode: "html_css_selector", extraction_expression: "main" });
    addRule(".date");
    addRule(".gone");
    fireEvent.click(screen.getByRole("button", { name: "Preview with these settings" }));

    expect(await screen.findByText("Text that will be compared")).toBeTruthy();
    expect(api.calls.find((c) => c.path === "/monitors/preview")?.body).toEqual({
      url: "https://example.com/news",
      extraction_mode: "html_css_selector",
      extraction_expression: "main",
      ignore_rules: [DATE_RULE, { kind: "css", expression: ".gone" }],
      ignore_case: false,
    });
    expect(screen.getByText(/removes 1 element$/)).toBeTruthy();
    expect(screen.getByText(/removes 0 elements/)).toBeTruthy();
    expect(screen.getByText(/matches nothing/)).toBeTruthy();
    // Page text is shown as text, never as HTML.
    expect(screen.getByText(/<b>28 Dec<\/b>/)).toBeTruthy();
    expect(document.querySelector("b")).toBeNull();
    expect(screen.getByLabelText("Compared text").textContent).toBe("Headline");
  });

  it("shows the reason when the preview fails", async () => {
    fakeApi({
      "POST /monitors/preview": () =>
        json({ detail: "Ignore rule 1: invalid CSS selector", code: "invalid_expression" }, 422),
    });
    setup();
    addRule("p[");
    fireEvent.click(screen.getByRole("button", { name: "Preview with these settings" }));
    expect(await screen.findByText(/Ignore rule 1: invalid CSS selector/)).toBeTruthy();
  });
});

describe("ComparisonForm: letter case", () => {
  it("is off by default and saved with the rules after confirming", async () => {
    const onSave = setup({ ignore_rules: [DATE_RULE] });
    expect(caseBox().checked).toBe(false);
    fireEvent.click(caseBox());
    expect(save().disabled).toBe(false);
    fireEvent.click(save());
    expect(
      await screen.findByText(/1 ignore rule will apply. Letter case will be ignored./),
    ).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Save comparison settings" }));
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith({ ignore_rules: [DATE_RULE], ignore_case: true }),
    );
  });

  it("can be turned off again and undone", () => {
    setup({ ignore_case: true });
    expect(caseBox().checked).toBe(true);
    expect(save().disabled).toBe(true);
    fireEvent.click(caseBox());
    expect(save().disabled).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Undo changes" }));
    expect(caseBox().checked).toBe(true);
    expect(save().disabled).toBe(true);
  });

  it("is not offered for JSON monitors", () => {
    setup({ extraction_mode: "json_full" });
    expect(screen.queryByLabelText("Ignore letter case")).toBeNull();
    expect(screen.getByText(/always compared exactly/)).toBeTruthy();
  });

  it("previews with the option and shows each stage", async () => {
    const api = fakeApi({
      "POST /monitors/preview": () =>
        json({
          ...PREVIEW,
          text: "SOLD OUT",
          text_length: 8,
          ignore_case: true,
          comparison_text: "sold out",
          comparison_text_length: 8,
          raw_text: "\n  SOLD\u00a0OUT \n",
          raw_text_length: 12,
        }),
    });
    setup({ extraction_mode: "html_css_selector", extraction_expression: "main" });
    fireEvent.click(caseBox());
    fireEvent.click(screen.getByRole("button", { name: "Preview with these settings" }));
    expect(await screen.findByText("Text that will be compared")).toBeTruthy();
    expect(api.calls.find((c) => c.path === "/monitors/preview")?.body).toMatchObject({
      ignore_rules: [],
      ignore_case: true,
    });
    expect(
      screen.getByText("Letter case", { selector: "dt" }).nextElementSibling?.textContent,
    ).toBe("ignored (compared in lower case)");
    expect(
      screen.getByText(/The text before the standard clean-up \(12 characters\)/),
    ).toBeTruthy();
    expect(screen.getByLabelText("Text before clean-up").textContent).toBe("\n  SOLD\u00a0OUT \n");
    expect(screen.getByLabelText("Compared text").textContent).toBe("sold out");
    expect(screen.getByText(/in lower case \(8 characters\)/)).toBeTruthy();
  });
});
