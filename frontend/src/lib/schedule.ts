import { formatDurationSeconds } from "./format";

export const INTERVAL_MIN_SECONDS = 10;
export const INTERVAL_MAX_SECONDS = 2_592_000;
export const GRACE_MIN_SECONDS = 0;
export const GRACE_MAX_SECONDS = 604_800;
export const MAX_SOURCE_CIDRS = 50;

export const TIME_UNITS = [
  { value: 1, label: "seconds" },
  { value: 60, label: "minutes" },
  { value: 3_600, label: "hours" },
  { value: 86_400, label: "days" },
] as const;

export type TimeUnit = (typeof TIME_UNITS)[number]["value"];

export interface DurationFieldValue {
  amount: string;
  unit: TimeUnit;
}

export function splitDuration(totalSeconds: number): DurationFieldValue {
  const safeSeconds = Math.max(0, Math.trunc(totalSeconds));
  if (safeSeconds === 0) {
    return { amount: "0", unit: 1 };
  }
  for (const unit of [86_400, 3_600, 60] as TimeUnit[]) {
    if (safeSeconds % unit === 0 && safeSeconds / unit >= 1) {
      return { amount: String(safeSeconds / unit), unit };
    }
  }
  return { amount: String(safeSeconds), unit: 1 };
}

export function parseDuration(
  amount: string,
  unit: TimeUnit,
  options: { minSeconds: number; maxSeconds: number; label: string },
): { seconds: number | null; error: string | null } {
  const trimmed = amount.trim();
  if (!trimmed) {
    return { seconds: null, error: `${options.label} is required.` };
  }
  const value = Number(trimmed);
  if (!Number.isFinite(value) || !Number.isInteger(value) || value < 0) {
    return {
      seconds: null,
      error: `${options.label} must be a whole, non-negative number.`,
    };
  }
  const seconds = value * unit;
  if (!Number.isSafeInteger(seconds)) {
    return { seconds: null, error: `${options.label} is too large.` };
  }
  if (seconds < options.minSeconds) {
    return {
      seconds: null,
      error: `${options.label} must be at least ${formatDurationSeconds(options.minSeconds)}.`,
    };
  }
  if (seconds > options.maxSeconds) {
    return {
      seconds: null,
      error: `${options.label} must be at most ${formatDurationSeconds(options.maxSeconds)}.`,
    };
  }
  return { seconds, error: null };
}

export function parseCidrLines(value: string): string[] {
  return value
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}
