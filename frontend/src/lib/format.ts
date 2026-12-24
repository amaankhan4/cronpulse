const dateTimeFormatter = new Intl.DateTimeFormat(undefined, {
  year: "numeric",
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

export function formatDateTime(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return dateTimeFormatter.format(date);
}

export function formatDurationSeconds(totalSeconds: number): string {
  if (!Number.isFinite(totalSeconds)) {
    return "—";
  }
  const seconds = Math.max(0, Math.round(totalSeconds));
  if (seconds === 0) {
    return "0 seconds";
  }
  const units: Array<[number, string]> = [
    [86_400, "day"],
    [3_600, "hour"],
    [60, "minute"],
    [1, "second"],
  ];
  const parts: string[] = [];
  let remaining = seconds;
  for (const [size, label] of units) {
    if (remaining >= size) {
      const count = Math.floor(remaining / size);
      remaining %= size;
      parts.push(`${count} ${label}${count === 1 ? "" : "s"}`);
    }
    if (parts.length === 2) {
      break;
    }
  }
  return parts.join(" ");
}

export function formatSchedule(intervalSeconds: number, graceSeconds: number): string {
  return `Every ${formatDurationSeconds(intervalSeconds)} · grace ${formatDurationSeconds(graceSeconds)}`;
}

export function formatDurationMs(durationMs: number | null | undefined): string {
  if (durationMs === null || durationMs === undefined) {
    return "—";
  }
  if (durationMs < 1_000) {
    return `${durationMs} ms`;
  }
  if (durationMs < 60_000) {
    const seconds = durationMs / 1_000;
    return `${seconds.toFixed(seconds < 10 ? 2 : 1).replace(/\.0+$/, "")} s`;
  }
  const totalSeconds = Math.round(durationMs / 1_000);
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return seconds ? `${minutes}m ${seconds}s` : `${minutes}m`;
}

export function formatSuccessRate(rate: number | null | undefined): string {
  if (rate === null || rate === undefined || !Number.isFinite(rate)) {
    return "—";
  }
  return `${(rate * 100).toFixed(1).replace(/\.0$/, "")}%`;
}

export function formatCooldown(seconds: number): string {
  if (seconds <= 0) {
    return "Cooldown disabled (0 seconds)";
  }
  return formatDurationSeconds(seconds);
}

export function formatExecutionStatus(status: string): string {
  return status.charAt(0).toUpperCase() + status.slice(1);
}
