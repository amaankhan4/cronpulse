const LABELS: Record<string, string> = {
  pending: "Pending",
  healthy: "Healthy",
  late: "Late",
  failed: "Failed",
  paused: "Paused",
  running: "Running",
  succeeded: "Succeeded",
  abandoned: "Abandoned",
  missed: "Missed run",
  failure: "Failure",
  recovered: "Recovered",
  open: "Open",
};

export function StatusBadge({
  status,
  label,
}: {
  status: string;
  label?: string;
}) {
  return (
    <span className={`badge badge-${status}`}>
      <span className="badge-dot" aria-hidden="true" />
      {label ?? LABELS[status] ?? status}
    </span>
  );
}
