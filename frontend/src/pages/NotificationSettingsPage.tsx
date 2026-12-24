import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../api";
import { errorMessage, isAbortError } from "../api/client";
import { EmptyState, ErrorBanner, InlineLoader } from "../components/Feedback";
import { formatCooldown } from "../lib/format";
import type { NotificationSettings, NotificationSettingsUpdate } from "../types";

export function NotificationSettingsPage() {
  const [settings, setSettings] = useState<NotificationSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [savingKey, setSavingKey] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [savedMessage, setSavedMessage] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    setLoading(true);
    setLoadError(null);
    api
      .getNotificationSettings(controller.signal)
      .then((nextSettings) => {
        if (active) {
          setSettings(nextSettings);
        }
      })
      .catch((caught: unknown) => {
        if (!active || isAbortError(caught)) {
          return;
        }
        setLoadError(errorMessage(caught));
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

  const retry = useCallback(() => setReloadKey((value) => value + 1), []);

  async function applyUpdate(key: string, payload: NotificationSettingsUpdate) {
    if (savingKey) {
      return;
    }
    setSavingKey(key);
    setSaveError(null);
    setSavedMessage(null);
    try {
      const updated = await api.updateNotificationSettings(payload);
      setSettings(updated);
      setSavedMessage("Notification settings updated.");
    } catch (caught) {
      setSaveError(errorMessage(caught));
    } finally {
      setSavingKey(null);
    }
  }

  if (loading && !settings) {
    return (
      <div className="page-stack">
        <div className="card">
          <InlineLoader label="Loading notification settings…" />
        </div>
      </div>
    );
  }

  if (loadError && !settings) {
    return (
      <div className="page-stack">
        <div className="page-heading">
          <div>
            <p className="eyebrow">Settings</p>
            <h1>Notification settings</h1>
          </div>
        </div>
        <ErrorBanner message={loadError} onRetry={retry} />
      </div>
    );
  }

  if (!settings) {
    return null;
  }

  const busy = savingKey !== null;
  const allEnabled = settings.monitors.every((monitor) => monitor.alerts_enabled);
  const allDisabled = settings.monitors.every((monitor) => !monitor.alerts_enabled);

  return (
    <div className="page-stack">
      <div className="page-heading">
        <div>
          <p className="eyebrow">Settings</p>
          <h1>Notification settings</h1>
          <p className="muted">
            Control where alert emails go and which monitors can send them.
          </p>
        </div>
        <Link className="btn btn-ghost" to="/">
          Back to dashboard
        </Link>
      </div>

      {settings.email_backend === "console" ? (
        <div className="alert alert-warning">
          <strong>Development email backend (console).</strong> Emails are printed to the worker
          logs instead of being delivered to an inbox. Production requires SMTP over TLS.
        </div>
      ) : settings.smtp_configured ? (
        <div className="alert alert-success">
          <strong>SMTP delivery is configured.</strong> Alerts and recovery emails are sent to{" "}
          {settings.account_email}.
        </div>
      ) : (
        <div className="alert alert-warning">
          <strong>SMTP delivery is not fully configured.</strong> Check the server configuration
          before relying on email alerts.
        </div>
      )}

      <section className="card" aria-labelledby="delivery-heading">
        <h2 id="delivery-heading">Delivery</h2>
        <dl className="detail-list">
          <div>
            <dt>Recipient</dt>
            <dd>{settings.account_email}</dd>
          </div>
          <div>
            <dt>Email backend</dt>
            <dd>{settings.email_backend === "smtp" ? "SMTP" : "Console (development)"}</dd>
          </div>
          <div>
            <dt>SMTP configured</dt>
            <dd>{settings.smtp_configured ? "Yes" : "No"}</dd>
          </div>
          <div>
            <dt>Alert cooldown</dt>
            <dd>{formatCooldown(settings.alert_cooldown_seconds)}</dd>
          </div>
        </dl>
        <p className="field-hint">
          The recipient is always your account email; there is no custom recipient or open relay.
          Cooldown and delivery backend are deployment configuration.
        </p>
      </section>

      <section className="card" aria-labelledby="per-monitor-heading">
        <div className="section-header">
          <h2 id="per-monitor-heading">Per-monitor alerts</h2>
          <span className="muted">
            {settings.monitors.length}{" "}
            {settings.monitors.length === 1 ? "monitor" : "monitors"}
          </span>
        </div>

        {saveError ? <ErrorBanner message={saveError} /> : null}
        {savedMessage ? (
          <p className="alert alert-success" role="status">
            {savedMessage}
          </p>
        ) : null}

        {settings.monitors.length === 0 ? (
          <EmptyState
            title="No monitors to configure"
            description="Create a monitor first; its alert toggle will appear here."
            action={
              <Link className="btn btn-primary" to="/monitors/new">
                New monitor
              </Link>
            }
          />
        ) : (
          <>
            <div className="bulk-actions">
              <span className="muted">Apply to all monitors:</span>
              <button
                type="button"
                className="btn btn-secondary btn-small"
                onClick={() => void applyUpdate("bulk", { alerts_enabled: true })}
                disabled={busy || allEnabled}
              >
                Enable all alerts
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-small"
                onClick={() => void applyUpdate("bulk", { alerts_enabled: false })}
                disabled={busy || allDisabled}
              >
                Disable all alerts
              </button>
            </div>

            <ul className="toggle-list">
              {settings.monitors.map((monitor) => (
                <li key={monitor.id} className="toggle-row">
                  <div className="toggle-row-text">
                    <Link to={`/monitors/${monitor.id}`}>{monitor.name}</Link>
                    <span className="field-hint">
                      {monitor.alerts_enabled
                        ? "Failure, missed-run, and recovery emails are enabled."
                        : "Silent incidents: no alert or recovery email is sent."}
                    </span>
                  </div>
                  <label className="switch-row">
                    <input
                      type="checkbox"
                      role="switch"
                      aria-label={`Alerts for ${monitor.name}`}
                      checked={monitor.alerts_enabled}
                      disabled={busy}
                      onChange={(event) =>
                        void applyUpdate(monitor.id, {
                          monitors: [
                            { id: monitor.id, alerts_enabled: event.target.checked },
                          ],
                        })
                      }
                    />
                    <span className="switch-label">
                      {monitor.alerts_enabled ? "On" : "Off"}
                    </span>
                  </label>
                </li>
              ))}
            </ul>
            <p className="field-hint">
              Changes apply to future incidents only. Enabling alerts during an existing silent
              incident does not send a retrospective alert.
            </p>
          </>
        )}
      </section>
    </div>
  );
}
