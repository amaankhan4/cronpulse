import { Link } from "react-router-dom";

import { formatDateTime, formatSchedule, formatSuccessRate } from "../lib/format";
import type { Monitor } from "../types";
import { StatusBadge } from "./StatusBadge";

export function MonitorCard({ monitor }: { monitor: Monitor }) {
  return (
    <article className="card monitor-card">
      <header className="monitor-card-header">
        <div className="monitor-card-title">
          <h3>
            <Link to={`/monitors/${monitor.id}`}>{monitor.name}</Link>
          </h3>
          {monitor.description ? (
            <p className="muted monitor-description">{monitor.description}</p>
          ) : null}
        </div>
        <StatusBadge status={monitor.status} />
      </header>

      <dl className="metric-grid">
        <div>
          <dt>7-day success</dt>
          <dd>{formatSuccessRate(monitor.stats.success_rate_7d)}</dd>
        </div>
        <div>
          <dt>Missed incidents (7d)</dt>
          <dd>{monitor.stats.missed_incidents_7d}</dd>
        </div>
        <div>
          <dt>Runs (7d)</dt>
          <dd>
            {monitor.stats.succeeded_7d + monitor.stats.failed_7d + monitor.stats.abandoned_7d}
          </dd>
        </div>
      </dl>

      <p className="schedule-line">{formatSchedule(monitor.interval_seconds, monitor.grace_seconds)}</p>
      <p className="monitor-meta">
        <span>Next due: {formatDateTime(monitor.next_due_at)}</span>
        <span>Last heartbeat: {formatDateTime(monitor.last_heartbeat_at)}</span>
      </p>

      <footer className="monitor-card-footer">
        <span className={`pill ${monitor.alerts_enabled ? "pill-on" : "pill-off"}`}>
          {monitor.alerts_enabled ? "Alerts on" : "Alerts off"}
        </span>
        <Link className="btn btn-secondary btn-small" to={`/monitors/${monitor.id}`}>
          View details
        </Link>
      </footer>
    </article>
  );
}
