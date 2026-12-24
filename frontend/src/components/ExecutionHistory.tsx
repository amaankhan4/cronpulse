import { useEffect, useState } from "react";

import { api } from "../api";
import { errorMessage } from "../api/client";
import { formatDateTime, formatDurationMs } from "../lib/format";
import type { Execution, ExecutionStatus } from "../types";
import { ErrorBanner, InlineLoader } from "./Feedback";
import { StatusBadge } from "./StatusBadge";

export function ExecutionHistory({
  monitorId,
  refreshKey,
}: {
  monitorId: string;
  refreshKey: number;
}) {
  const [statusFilter, setStatusFilter] = useState<ExecutionStatus | "">("");
  const [items, setItems] = useState<Execution[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [retryKey, setRetryKey] = useState(0);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadMoreError, setLoadMoreError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    setLoadMoreError(null);
    api
      .listExecutions(monitorId, {
        status: statusFilter || undefined,
        limit: 20,
      })
      .then((page) => {
        if (!active) {
          return;
        }
        setItems(page.items);
        setNextCursor(page.next_cursor);
      })
      .catch((caught: unknown) => {
        if (!active) {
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
    };
  }, [monitorId, statusFilter, refreshKey, retryKey]);

  async function handleLoadMore() {
    if (!nextCursor || loadingMore) {
      return;
    }
    setLoadingMore(true);
    setLoadMoreError(null);
    try {
      const page = await api.listExecutions(monitorId, {
        status: statusFilter || undefined,
        cursor: nextCursor,
        limit: 20,
      });
      setItems((current) => {
        const seen = new Set(current.map((item) => item.execution_id));
        return [...current, ...page.items.filter((item) => !seen.has(item.execution_id))];
      });
      setNextCursor(page.next_cursor);
    } catch (caught) {
      setLoadMoreError(errorMessage(caught));
    } finally {
      setLoadingMore(false);
    }
  }

  return (
    <section className="card" aria-labelledby="executions-heading">
      <div className="section-header">
        <h2 id="executions-heading">Executions</h2>
        <label className="inline-field">
          <span className="field-label">Status</span>
          <select
            aria-label="Filter executions by status"
            value={statusFilter}
            onChange={(event) => setStatusFilter(event.target.value as ExecutionStatus | "")}
          >
            <option value="">All statuses</option>
            <option value="running">Running</option>
            <option value="succeeded">Succeeded</option>
            <option value="failed">Failed</option>
            <option value="abandoned">Abandoned</option>
          </select>
        </label>
      </div>

      {loading ? (
        <InlineLoader label="Loading executions…" />
      ) : error ? (
        <ErrorBanner message={error} onRetry={() => setRetryKey((value) => value + 1)} />
      ) : items.length === 0 ? (
        <p className="muted">
          {statusFilter
            ? "No executions match this status filter."
            : "No executions recorded yet. Send a heartbeat from your job to see runs here."}
        </p>
      ) : (
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">Status</th>
                <th scope="col">Execution ID</th>
                <th scope="col">Started</th>
                <th scope="col">Duration</th>
                <th scope="col">Completed</th>
                <th scope="col">Failure message</th>
              </tr>
            </thead>
            <tbody>
              {items.map((execution) => (
                <tr key={execution.execution_id}>
                  <td>
                    <StatusBadge status={execution.status} />
                  </td>
                  <td>
                    <code className="mono-id">{execution.execution_id}</code>
                  </td>
                  <td>{formatDateTime(execution.started_at)}</td>
                  <td>{formatDurationMs(execution.duration_ms)}</td>
                  <td>{formatDateTime(execution.completed_at)}</td>
                  <td className="wrap-cell">{execution.failure_message ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {loadMoreError ? <ErrorBanner message={loadMoreError} /> : null}
      {nextCursor && !loading && !error ? (
        <div className="load-more">
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => void handleLoadMore()}
            disabled={loadingMore}
          >
            {loadingMore ? "Loading more…" : "Load more executions"}
          </button>
        </div>
      ) : null}
    </section>
  );
}
