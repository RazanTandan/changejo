import { describe, expect, it } from "vitest";

import { FAILURE_LABELS, retryLabel, retryOutcome } from "@/lib/reliability";
import type { CheckRun } from "@/types/api";

const failed = (overrides: Partial<CheckRun>): CheckRun => ({
  id: 1,
  monitor_id: 1,
  started_at: "2026-12-10T12:00:00Z",
  finished_at: "2026-12-10T12:00:01Z",
  status: "failed",
  http_status_code: null,
  duration_ms: 10,
  error_code: "timeout",
  error_message: "Timed out",
  observation_id: null,
  attempt: 1,
  not_modified: false,
  retry_after_seconds: null,
  retry_at: null,
  failure_category: "timeout",
  temporary_failure: true,
  settings_version: null,
  baseline_reason: null,
  ...overrides,
});

const format = (iso: string) => `<${iso}>`;

describe("reliability helpers", () => {
  it("names retries, not first attempts", () => {
    expect(retryLabel(1)).toBeNull();
    expect(retryLabel(2)).toBe("Retry 1");
    expect(retryLabel(3)).toBe("Retry 2");
  });

  it("says what happens after a failure", () => {
    expect(retryOutcome(failed({ retry_at: "T" }), format)).toBe("Will be retried at <T>.");
    expect(retryOutcome(failed({ retry_at: "T", retry_after_seconds: 30 }), format)).toBe(
      "Will be retried at <T> (the website asked to wait 30 s).",
    );
    expect(retryOutcome(failed({}), format)).toMatch(/No more retries/);
    expect(retryOutcome(failed({ temporary_failure: false }), format)).toMatch(/Not retried/);
    expect(
      retryOutcome(failed({ temporary_failure: false, failure_category: "interrupted" }), format),
    ).toMatch(/as soon as the backend runs/);
    expect(retryOutcome(failed({ status: "unchanged" }), format)).toBeNull();
  });

  it("has a label for every failure category", () => {
    for (const label of Object.values(FAILURE_LABELS)) expect(label.length).toBeGreaterThan(3);
    expect(FAILURE_LABELS.all_ignored).toBe("Everything ignored by the rules");
  });
});
