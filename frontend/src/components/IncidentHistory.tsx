import { useEffect, useState } from "react";

import { api } from "../api";
import { errorMessage } from "../api/client";
import { formatDateTime } from "../lib/format";
import type { Incident } from "../types";
import { ErrorBanner, InlineLoader } from "./Feedback";
import { StatusBadge } from "./StatusBadge";

export function IncidentHistory({
  monitorId,
  refreshKey,
}: {
  monitorId: string;
  refreshKey: number;
}) {
  const [items, setItems] = useState<Incident[]>([]);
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
      .listIncidents(monitorId, { limit: 20 })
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
  }, [monitorId, refreshKey, retryKey]);

  async function handleLoadMore() {
    if (!nextCursor || loadingMore) {
      return;
    }
    setLoadingMore(true);
    setLoadMoreError(null);
    try {
      const page = await api.listIncidents(monitorId, {
        cursor: nextCursor,
        limit: 20,
      });
      setItems((current) => {
        const seen = new Set(current.map((item) => item.id));
        return [...current, ...page.items.filter((item) => !seen.has(item.id))];
      });
      setNextCursor(page.next_cursor);
    } catch (caught) {
      setLoadMoreError(errorMessage(caught));
    } finally {
      setLoadingMore(false);
    }
  }

  return (
    <section className="card" aria-labelledby="incidents-heading">
      <div className="section-header">
        <h2 id="incidents-heading">Incidents</h2>
        <span className="muted">Failure and missed-run history</span>
      </div>

      {loading ? (
        <InlineLoader label="Loading incidents…" />
      ) : error ? (
        <ErrorBanner message={error} onRetry={() => setRetryKey((value) => value + 1)} />
      ) : items.length === 0 ? (
        <p className="muted">No incidents recorded.</p>
      ) : (
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">Kind</th>
                <th scope="col">Opened</th>
                <th scope="col">Resolved</th>
                <th scope="col">Resolution</th>
                <th scope="col">Alert</th>
              </tr>
            </thead>
            <tbody>
              {items.map((incident) => (
                <tr key={incident.id}>
                  <td>
                    <StatusBadge status={incident.kind} />
                  </td>
                  <td>{formatDateTime(incident.opened_at)}</td>
                  <td>{formatDateTime(incident.resolved_at)}</td>
                  <td>
                    {incident.resolved_at ? (
                      <StatusBadge status={incident.resolution ?? "resolved"} />
                    ) : (
                      <StatusBadge status="open" />
                    )}
                  </td>
                  <td>
                    <span
                      className={`pill ${incident.alert_enqueued_at ? "pill-on" : "pill-off"}`}
                    >
                      {incident.alert_enqueued_at ? "Alert enqueued" : "No alert"}
                    </span>
                  </td>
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
            {loadingMore ? "Loading more…" : "Load more incidents"}
          </button>
        </div>
      ) : null}
    </section>
  );
}
