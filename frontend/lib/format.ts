// Display helpers. Times come from the API as UTC ISO strings and are shown
// in the browser's local time zone, always in the same format.

const dateTimeFormat = new Intl.DateTimeFormat(undefined, {
  year: "numeric",
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "—" : dateTimeFormat.format(date);
}

/** "in 5 min", "3 h ago", "just now", ... relative to ``now``. */
export function formatRelative(iso: string | null | undefined, now: number): string {
  if (!iso) return "—";
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "—";
  const seconds = Math.round((then - now) / 1000);
  const abs = Math.abs(seconds);
  if (abs < 30) return seconds <= 0 ? "just now" : "now";
  let text: string;
  if (abs < 90) text = "1 min";
  else if (abs < 3600) text = `${Math.round(abs / 60)} min`;
  else if (abs < 86_400) text = `${Math.round(abs / 3600)} h`;
  else text = `${Math.round(abs / 86_400)} d`;
  return seconds < 0 ? `${text} ago` : `in ${text}`;
}

export function formatInterval(seconds: number): string {
  if (seconds % 86_400 === 0) return plural(seconds / 86_400, "day");
  if (seconds % 3600 === 0) return plural(seconds / 3600, "hour");
  if (seconds % 60 === 0) return plural(seconds / 60, "minute");
  return plural(seconds, "second");
}

function plural(count: number, unit: string): string {
  return `${count} ${unit}${count === 1 ? "" : "s"}`;
}

/** Shorten long text (e.g. URLs) in the middle, keeping both ends readable. */
export function truncateMiddle(text: string, max: number): string {
  if (text.length <= max) return text;
  const keep = max - 1;
  const head = Math.ceil(keep * 0.6);
  return `${text.slice(0, head)}…${text.slice(text.length - (keep - head))}`;
}

export function formatCount(value: number): string {
  return new Intl.NumberFormat().format(value);
}

/** Common check intervals, filtered to the configured limits. */
export const INTERVAL_PRESETS = [
  300,
  900,
  1800,
  3600,
  3 * 3600,
  6 * 3600,
  12 * 3600,
  86_400,
  3 * 86_400,
  7 * 86_400,
];

export function intervalOptions(min: number, max: number, current?: number): number[] {
  const options = INTERVAL_PRESETS.filter((s) => s >= min && s <= max);
  if (current !== undefined && !options.includes(current)) options.push(current);
  if (options.length === 0) options.push(min);
  return options.sort((a, b) => a - b);
}
