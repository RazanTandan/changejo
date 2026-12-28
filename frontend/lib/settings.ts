// Comparison settings versions and baselines in plain words (V3).
// Backend rules: app/services/history.py (baseline reasons) and
// app/services/comparison_configs.py (versions).

import { describeWatch } from "@/lib/extraction";
import type { CheckRun, IgnoreRule, ExtractionMode } from "@/types/api";

/** Why a check saved a new baseline instead of comparing. */
export function baselineReason(run: CheckRun): string | null {
  switch (run.baseline_reason) {
    case "first_check":
      return "first check";
    case "new_url":
      return "new URL";
    case "new_settings":
      return run.settings_version === null
        ? "new settings"
        : `new settings (version ${run.settings_version})`;
    case "new_text_rules":
      return "an update of ChangeJo changed how the text is made";
    default:
      return null;
  }
}

interface Settings {
  extraction_mode: ExtractionMode;
  extraction_expression: string | null;
  ignore_rules: IgnoreRule[];
  ignore_case: boolean;
}

/** "Whole page · 1 ignore rule · letter case ignored" */
export function describeSettings(settings: Settings): string {
  const parts = [describeWatch(settings.extraction_mode, settings.extraction_expression)];
  const rules = settings.ignore_rules.length;
  parts.push(rules === 0 ? "no ignore rules" : `${rules} ignore rule${rules === 1 ? "" : "s"}`);
  if (settings.ignore_case) parts.push("letter case ignored");
  return parts.join(" · ");
}
