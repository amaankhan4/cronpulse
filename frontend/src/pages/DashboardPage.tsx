import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../api";
import { errorMessage, isAbortError } from "../api/client";
import { EmptyState, ErrorBanner, InlineLoader } from "../components/Feedback";
import { MonitorCard } from "../components/MonitorCard";
import { StatusBadge } from "../components/StatusBadge";
import { usePolling } from "../hooks/usePolling";
import { formatDateTime, formatDurationMs } from "../lib/format";
import type { DashboardSummary, Monitor } from "../types";

const SUMMARY_POLL_MS = 20_000;

export function DashboardPage() {
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [monitors, setMonitors] = useState<Monitor[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadMoreError, setLoadMoreError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setLoadMoreError(null);

    Promise.all([
      api.getDashboardSummary(controller.signal),
      api.listMonitors({ limit: 20, signal: controller.signal }),
    ])
      .then(([nextSummary, page]) => {
        if (!active) {
          return;
        }
        setSummary(nextSummary);
        setMonitors(page.items);
        setNextCursor(page.next_cursor);
      })
      .catch((caught: unknown) => {
        if (!active || isAbortError(caught)) {
          return;
        }
        setError(errorMessage(caught));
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
  }, [reloadKey]);

  usePolling(
    async () => {
      const nextSummary = await api.getDashboardSummary();
      setSummary(nextSummary);
    },
    SUMMARY_POLL_MS,
    Boolean(summary) && !loading,
  );

  async function handleRefresh() {
    setRefreshing(true);
    setRefreshError(null);
    setLoadMoreError(null);
    try {
      const [nextSummary, page] = await Promise.all([
        api.getDashboardSummary(),
        api.listMonitors({ limit: 20 }),
      ]);
      setSummary(nextSummary);
      setMonitors(page.items);
      setNextCursor(page.next_cursor);
    } catch (caught) {
      setRefreshError(errorMessage(caught));
    } finally {
      setRefreshing(false);
    }
  }

  async function handleLoadMore() {
    if (!nextCursor || loadingMore) {
      return;
    }
    setLoadingMore(true);
    setLoadMoreError(null);
    try {
      const page = await api.listMonitors({ cursor: nextCursor, limit: 20 });
      setMonitors((current) => {
        const seen = new Set(current.map((monitor) => monitor.id));
        return [...current, ...page.items.filter((monitor) => !seen.has(monitor.id))];
      });
      setNextCursor(page.next_cursor);
    } catch (caught) {
      setLoadMoreError(errorMessage(caught));
    } finally {
      setLoadingMore(false);
    }
  }

  const retry = useCallback(() => setReloadKey((value) => value + 1), []);

  return (
    <div className="page-stack">
      <div className="page-heading">
        <div>
          <p className="eyebrow">Dashboard</p>
          <h1>Overview</h1>
          <p className="muted">
            Monitor health, open incidents, and recent runs across all of your jobs.
          </p>
        </div>
        <div className="heading-actions">
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => void handleRefresh()}
            disabled={refreshing || loading}
          >
            {refreshing ? "Refreshing…" : "Refresh"}
          </button>
          <Link className="btn btn-primary" to="/monitors/new">
            New monitor
          </Link>
        </div>
      </div>

      {refreshError ? <ErrorBanner message={refreshError} /> : null}

      {loading ? (
        <div className="card">
          <InlineLoader label="Loading dashboard…" />
        </div>
      ) : error && !summary ? (
        <ErrorBanner message={error} onRetry={retry} />
      ) : summary ? (
        <>
          <section aria-labelledby="summary-heading">
            <h2 id="summary-heading" className="sr-only">
              Monitor summary
            </h2>
            <div className="stats-grid">
              <div className="stat-card stat-total">
                <span className="stat-label">Total monitors</span>
                <strong className="stat-value">{summary.counts.total}</strong>
              </div>
              <div className="stat-card stat-healthy">
                <span className="stat-label">Healthy</span>
                <strong className="stat-value">{summary.counts.healthy}</strong>
              </div>
              <div className="stat-card stat-late">
                <span className="stat-label">Late</span>
                <strong className="stat-value">{summary.counts.late}</strong>
              </div>
              <div className="stat-card stat-failed">
                <span className="stat-label">Failed</span>
                <strong className="stat-value">{summary.counts.failed}</strong>
              </div>
              <div className="stat-card stat-pending">
                <span className="stat-label">Pending</span>
                <strong className="stat-value">{summary.counts.pending}</strong>
              </div>
              <div className="stat-card stat-paused">
                <span className="stat-label">Paused</span>
                <strong className="stat-value">{summary.counts.paused}</strong>
              </div>
              <div
                className={`stat-card stat-incidents${summary.active_incidents > 0 ? " stat-incidents-active" : ""}`}
              >
                <span className="stat-label">Active incidents</span>
                <strong className="stat-value">{summary.active_incidents}</strong>
              </div>
            </div>
          </section>

          <section className="section-block" aria-labelledby="monitors-heading">
            <div className="section-header">
              <h2 id="monitors-heading">Monitors</h2>
              <span className="muted">
                {summary.counts.total} {summary.counts.total === 1 ? "monitor" : "monitors"}
              </span>
            </div>
            {monitors.length === 0 ? (
              <div className="card">
                <EmptyState
                  title="No monitors yet"
                  description="Create a monitor to get a one-time heartbeat URL for your job."
                  action={
                    <Link className="btn btn-primary" to="/monitors/new">
                      Create your first monitor
                    </Link>
                  }
                />
              </div>
            ) : (
              <>
                <div className="monitor-grid">
                  {monitors.map((monitor) => (
                    <MonitorCard key={monitor.id} monitor={monitor} />
                  ))}
                </div>
                {loadMoreError ? <ErrorBanner message={loadMoreError} /> : null}
                {nextCursor ? (
                  <div className="load-more">
                    <button
                      type="button"
                      className="btn btn-secondary"
                      onClick={() => void handleLoadMore()}
                      disabled={loadingMore}
                    >
                      {loadingMore ? "Loading more…" : "Load more monitors"}
                    </button>
                  </div>
                ) : null}
              </>
            )}
          </section>

          <section className="card" aria-labelledby="recent-heading">
            <div className="section-header">
              <h2 id="recent-heading">Recent executions</h2>
              <span className="muted">Last 20 runs across your monitors</span>
            </div>
            {summary.recent_executions.length === 0 ? (
              <p className="muted">
                No executions yet. Send a heartbeat from a job to see runs here.
              </p>
            ) : (
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th scope="col">Monitor</th>
                      <th scope="col">Status</th>
                      <th scope="col">Started</th>
                      <th scope="col">Duration</th>
                      <th scope="col">Details</th>
                    </tr>
                  </thead>
                  <tbody>
                    {summary.recent_executions.map((execution) => (
                      <tr key={`${execution.monitor_id}:${execution.execution_id}`}>
                        <td>
                          <Link to={`/monitors/${execution.monitor_id}`}>
                            {execution.monitor_name}
                          </Link>
                        </td>
                        <td>
                          <StatusBadge status={execution.status} />
                        </td>
                        <td>{formatDateTime(execution.started_at)}</td>
                        <td>{formatDurationMs(execution.duration_ms)}</td>
                        <td className="wrap-cell">{execution.failure_message ?? "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      ) : null}
    </div>
  );
}
