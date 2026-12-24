import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { api } from "../api";
import { ApiError, errorMessage, isAbortError } from "../api/client";
import { ExecutionHistory } from "../components/ExecutionHistory";
import { ErrorBanner, InlineLoader } from "../components/Feedback";
import { HeartbeatUrlReveal } from "../components/HeartbeatUrlReveal";
import { IncidentHistory } from "../components/IncidentHistory";
import { MonitorEditForm } from "../components/MonitorEditForm";
import { StatusBadge } from "../components/StatusBadge";
import { usePolling } from "../hooks/usePolling";
import {
  formatDateTime,
  formatDurationSeconds,
  formatSchedule,
  formatSuccessRate,
} from "../lib/format";
import type { Monitor } from "../types";

type ActionName = "pause" | "resume" | "rotate" | "delete";
type ConfirmAction = "rotate" | "delete";

const MONITOR_POLL_MS = 20_000;

export function MonitorDetailPage() {
  const { monitorId } = useParams<{ monitorId: string }>();
  const navigate = useNavigate();
  const [monitor, setMonitor] = useState<Monitor | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<{ message: string; status: number | null } | null>(
    null,
  );
  const [reloadKey, setReloadKey] = useState(0);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionBusy, setActionBusy] = useState<ActionName | null>(null);
  const [confirmAction, setConfirmAction] = useState<ConfirmAction | null>(null);
  const [rotatedUrl, setRotatedUrl] = useState<string | null>(null);
  const [historyRefreshKey, setHistoryRefreshKey] = useState(0);

  useEffect(() => {
    if (!monitorId) {
      return;
    }
    let active = true;
    const controller = new AbortController();
    setLoading(true);
    setLoadError(null);
    setMonitor(null);
    setRotatedUrl(null);
    setConfirmAction(null);
    setActionError(null);

    api
      .getMonitor(monitorId, controller.signal)
      .then((nextMonitor) => {
        if (active) {
          setMonitor(nextMonitor);
        }
      })
      .catch((caught: unknown) => {
        if (!active || isAbortError(caught)) {
          return;
        }
        setLoadError({
          message: errorMessage(caught),
          status: caught instanceof ApiError ? caught.status : null,
        });
      })
      .finally(() => {
        if (active) {
          setLoading(false);
        }
      });

    return () => {
      active = false;
      controller.abort();
    };
  }, [monitorId, reloadKey]);

  const retryLoad = useCallback(() => setReloadKey((value) => value + 1), []);

  usePolling(
    async () => {
      if (!monitorId) {
        return;
      }
      const nextMonitor = await api.getMonitor(monitorId);
      setMonitor(nextMonitor);
    },
    MONITOR_POLL_MS,
    Boolean(monitor) && !loading,
  );

  async function handleLifecycle(action: "pause" | "resume") {
    if (!monitor || actionBusy) {
      return;
    }
    setActionBusy(action);
    setActionError(null);
    setConfirmAction(null);
    try {
      const updated =
        action === "pause"
          ? await api.pauseMonitor(monitor.id)
          : await api.resumeMonitor(monitor.id);
      setMonitor(updated);
      setHistoryRefreshKey((value) => value + 1);
    } catch (caught) {
      setActionError(errorMessage(caught));
    } finally {
      setActionBusy(null);
    }
  }

  async function handleConfirmRotate() {
    if (!monitor || actionBusy) {
      return;
    }
    setActionBusy("rotate");
    setActionError(null);
    try {
      const result = await api.rotateHeartbeat(monitor.id);
      const { heartbeat_url, ...updatedMonitor } = result;
      setMonitor(updatedMonitor);
      setRotatedUrl(heartbeat_url);
      setConfirmAction(null);
    } catch (caught) {
      setActionError(errorMessage(caught));
    } finally {
      setActionBusy(null);
    }
  }

  async function handleConfirmDelete() {
    if (!monitor || actionBusy) {
      return;
    }
    setActionBusy("delete");
    setActionError(null);
    try {
      await api.deleteMonitor(monitor.id);
      navigate("/", { replace: true });
    } catch (caught) {
      setActionError(errorMessage(caught));
      setActionBusy(null);
    }
  }

  function handleMonitorUpdated(updated: Monitor) {
    setMonitor(updated);
    setHistoryRefreshKey((value) => value + 1);
  }

  if (loading && !monitor) {
    return (
      <div className="page-stack">
        <Link className="back-link" to="/">
          ← Back to dashboard
        </Link>
        <div className="card">
          <InlineLoader label="Loading monitor…" />
        </div>
      </div>
    );
  }

  if (loadError && !monitor) {
    return (
      <div className="page-stack">
        <Link className="back-link" to="/">
          ← Back to dashboard
        </Link>
        {loadError.status === 404 ? (
          <section className="card">
            <h1>Monitor not found</h1>
            <p className="muted">
              This monitor does not exist or is not available to your account.
            </p>
            <Link className="btn btn-primary" to="/">
              Back to dashboard
            </Link>
          </section>
        ) : (
          <ErrorBanner message={loadError.message} onRetry={retryLoad} />
        )}
      </div>
    );
  }

  if (!monitor) {
    return null;
  }

  const paused = monitor.status === "paused";

  return (
    <div className="page-stack">
      <Link className="back-link" to="/">
        ← Back to dashboard
      </Link>

      <div className="page-heading">
        <div>
          <p className="eyebrow">Monitor</p>
          <div className="title-row">
            <h1>{monitor.name}</h1>
            <StatusBadge status={monitor.status} />
          </div>
          {monitor.description ? <p className="muted">{monitor.description}</p> : null}
          <p className="muted schedule-line">
            {formatSchedule(monitor.interval_seconds, monitor.grace_seconds)}
          </p>
        </div>
        <div className="heading-actions">
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => void handleLifecycle(paused ? "resume" : "pause")}
            disabled={actionBusy !== null}
          >
            {actionBusy === "pause"
              ? "Pausing…"
              : actionBusy === "resume"
                ? "Resuming…"
                : paused
                  ? "Resume monitor"
                  : "Pause monitor"}
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => setConfirmAction("rotate")}
            disabled={actionBusy !== null}
          >
            Rotate heartbeat
          </button>
          <button
            type="button"
            className="btn btn-danger"
            onClick={() => setConfirmAction("delete")}
            disabled={actionBusy !== null}
          >
            Delete monitor
          </button>
        </div>
      </div>

      {actionError ? <ErrorBanner message={actionError} /> : null}

      {rotatedUrl ? (
        <section className="card secret-card" aria-labelledby="rotated-heading">
          <h2 id="rotated-heading">New heartbeat URL</h2>
          <HeartbeatUrlReveal url={rotatedUrl} onDismiss={() => setRotatedUrl(null)} />
        </section>
      ) : null}

      {confirmAction === "rotate" ? (
        <section className="card confirm-card" aria-labelledby="confirm-rotate-heading">
          <h2 id="confirm-rotate-heading">Rotate heartbeat URL?</h2>
          <p className="muted">
            The current heartbeat URL stops working immediately. Jobs using it will receive 401
            responses until they are updated with the new URL, which is shown only once.
          </p>
          <div className="form-actions">
            <button
              type="button"
              className="btn btn-danger"
              onClick={() => void handleConfirmRotate()}
              disabled={actionBusy !== null}
            >
              {actionBusy === "rotate" ? "Rotating…" : "Confirm rotation"}
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => setConfirmAction(null)}
              disabled={actionBusy !== null}
            >
              Cancel
            </button>
          </div>
        </section>
      ) : null}

      {confirmAction === "delete" ? (
        <section className="card confirm-card" aria-labelledby="confirm-delete-heading">
          <h2 id="confirm-delete-heading">Delete this monitor?</h2>
          <p className="muted">
            This permanently deletes the monitor, its heartbeat URL, execution history, incident
            history, and pending notifications. This cannot be undone.
          </p>
          <div className="form-actions">
            <button
              type="button"
              className="btn btn-danger"
              onClick={() => void handleConfirmDelete()}
              disabled={actionBusy !== null}
            >
              {actionBusy === "delete" ? "Deleting…" : "Delete permanently"}
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => setConfirmAction(null)}
              disabled={actionBusy !== null}
            >
              Cancel
            </button>
          </div>
        </section>
      ) : null}

      <section aria-labelledby="monitor-stats-heading">
        <h2 id="monitor-stats-heading" className="sr-only">
          Seven-day statistics
        </h2>
        <div className="stats-grid stats-grid-compact">
          <div className="stat-card stat-healthy">
            <span className="stat-label">7-day success rate</span>
            <strong className="stat-value">
              {formatSuccessRate(monitor.stats.success_rate_7d)}
            </strong>
          </div>
          <div className="stat-card stat-healthy">
            <span className="stat-label">Succeeded (7d)</span>
            <strong className="stat-value">{monitor.stats.succeeded_7d}</strong>
          </div>
          <div className="stat-card stat-failed">
            <span className="stat-label">Failed (7d)</span>
            <strong className="stat-value">{monitor.stats.failed_7d}</strong>
          </div>
          <div className="stat-card stat-late">
            <span className="stat-label">Abandoned (7d)</span>
            <strong className="stat-value">{monitor.stats.abandoned_7d}</strong>
          </div>
          <div className="stat-card stat-incidents">
            <span className="stat-label">Missed incidents (7d)</span>
            <strong className="stat-value">{monitor.stats.missed_incidents_7d}</strong>
          </div>
        </div>
      </section>

      <section className="card" aria-labelledby="configuration-heading">
        <h2 id="configuration-heading">Configuration</h2>
        <dl className="detail-list">
          <div>
            <dt>Status</dt>
            <dd>
              <StatusBadge status={monitor.status} />
            </dd>
          </div>
          <div>
            <dt>Interval</dt>
            <dd>{formatDurationSeconds(monitor.interval_seconds)}</dd>
          </div>
          <div>
            <dt>Grace period</dt>
            <dd>{formatDurationSeconds(monitor.grace_seconds)}</dd>
          </div>
          <div>
            <dt>Next due</dt>
            <dd>{formatDateTime(monitor.next_due_at)}</dd>
          </div>
          <div>
            <dt>Last heartbeat</dt>
            <dd>{formatDateTime(monitor.last_heartbeat_at)}</dd>
          </div>
          <div>
            <dt>Status changed</dt>
            <dd>{formatDateTime(monitor.status_changed_at)}</dd>
          </div>
          <div>
            <dt>Created</dt>
            <dd>{formatDateTime(monitor.created_at)}</dd>
          </div>
          <div>
            <dt>Email alerts</dt>
            <dd>
              <span className={`pill ${monitor.alerts_enabled ? "pill-on" : "pill-off"}`}>
                {monitor.alerts_enabled ? "Enabled" : "Disabled"}
              </span>
            </dd>
          </div>
          <div className="detail-list-wide">
            <dt>Source CIDR allowlist</dt>
            <dd>
              {monitor.allowed_source_cidrs.length === 0 ? (
                <span>Any source (no restriction)</span>
              ) : (
                <>
                  <ul className="cidr-list">
                    {monitor.allowed_source_cidrs.map((cidr) => (
                      <li key={cidr}>
                        <code>{cidr}</code>
                      </li>
                    ))}
                  </ul>
                  <p className="field-hint">
                    Defense-in-depth only. Dynamic IPs and shared NAT can cause heartbeats to be
                    rejected with a generic 403.
                  </p>
                </>
              )}
            </dd>
          </div>
        </dl>
      </section>

      <section className="card" aria-labelledby="edit-heading">
        <h2 id="edit-heading">Edit monitor</h2>
        <MonitorEditForm key={monitor.id} monitor={monitor} onUpdated={handleMonitorUpdated} />
      </section>

      <div className="section-header">
        <h2>History</h2>
        <button
          type="button"
          className="btn btn-secondary btn-small"
          onClick={() => setHistoryRefreshKey((value) => value + 1)}
        >
          Refresh history
        </button>
      </div>

      <ExecutionHistory monitorId={monitor.id} refreshKey={historyRefreshKey} />
      <IncidentHistory monitorId={monitor.id} refreshKey={historyRefreshKey} />
    </div>
  );
}
