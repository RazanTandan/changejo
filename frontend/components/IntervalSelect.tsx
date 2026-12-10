"use client";

import { formatInterval, intervalOptions } from "@/lib/format";

export function IntervalSelect({
  id,
  min,
  max,
  value,
  onChange,
}: {
  id: string;
  min: number;
  max: number;
  value: number;
  onChange: (seconds: number) => void;
}) {
  return (
    <select id={id} value={value} onChange={(event) => onChange(Number(event.target.value))}>
      {intervalOptions(min, max, value).map((seconds) => (
        <option key={seconds} value={seconds}>
          {formatInterval(seconds)}
        </option>
      ))}
    </select>
  );
}
