import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";

import { api } from "../api";
import { errorMessage } from "../api/client";
import { DurationInput } from "../components/DurationInput";
import { ErrorBanner } from "../components/Feedback";
import { HeartbeatUrlReveal } from "../components/HeartbeatUrlReveal";
import {
  GRACE_MAX_SECONDS,
  GRACE_MIN_SECONDS,
  INTERVAL_MAX_SECONDS,
  INTERVAL_MIN_SECONDS,
  MAX_SOURCE_CIDRS,
  parseCidrLines,
  parseDuration,
  type TimeUnit,
} from "../lib/schedule";
import type { MonitorCreated } from "../types";

export function CreateMonitorPage() {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [intervalAmount, setIntervalAmount] = useState("5");
  const [intervalUnit, setIntervalUnit] = useState<TimeUnit>(60);
  const [graceAmount, setGraceAmount] = useState("1");
  const [graceUnit, setGraceUnit] = useState<TimeUnit>(60);
  const [alertsEnabled, setAlertsEnabled] = useState(true);
  const [cidrText, setCidrText] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const [intervalError, setIntervalError] = useState<string | null>(null);
  const [graceError, setGraceError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [created, setCreated] = useState<MonitorCreated | null>(null);

  function resetForm() {
    setName("");
    setDescription("");
    setIntervalAmount("5");
    setIntervalUnit(60);
    setGraceAmount("1");
    setGraceUnit(60);
    setAlertsEnabled(true);
    setCidrText("");
    setFormError(null);
    setIntervalError(null);
    setGraceError(null);
    setCreated(null);
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError(null);
    setIntervalError(null);
    setGraceError(null);

    if (!name.trim()) {
      setFormError("Monitor name is required.");
      return;
    }
    const interval = parseDuration(intervalAmount, intervalUnit, {
      minSeconds: INTERVAL_MIN_SECONDS,
      maxSeconds: INTERVAL_MAX_SECONDS,
      label: "Interval",
    });
    const grace = parseDuration(graceAmount, graceUnit, {
      minSeconds: GRACE_MIN_SECONDS,
      maxSeconds: GRACE_MAX_SECONDS,
      label: "Grace period",
    });
    setIntervalError(interval.error);
    setGraceError(grace.error);

    const cidrs = parseCidrLines(cidrText);
    if (cidrs.length > MAX_SOURCE_CIDRS) {
      setFormError(`Enter at most ${MAX_SOURCE_CIDRS} source CIDRs.`);
      return;
    }
    if (interval.error || grace.error || interval.seconds === null || grace.seconds === null) {
      return;
    }

    setSubmitting(true);
    try {
      const result = await api.createMonitor({
        name: name.trim(),
        description: description.trim() ? description.trim() : null,
        interval_seconds: interval.seconds,
        grace_seconds: grace.seconds,
        alerts_enabled: alertsEnabled,
        allowed_source_cidrs: cidrs,
      });
      setCreated(result);
    } catch (error) {
      setFormError(errorMessage(error));
    } finally {
      setSubmitting(false);
    }
  }

  if (created) {
    return (
      <div className="page-stack">
        <div className="page-heading">
          <div>
            <p className="eyebrow">Monitor created</p>
            <h1>{created.name}</h1>
            <p className="muted">
              Add this heartbeat URL to your job. The schedule is active immediately.
            </p>
          </div>
        </div>
        <section className="card" aria-label="One-time heartbeat URL">
          <HeartbeatUrlReveal url={created.heartbeat_url} />
          <div className="form-actions">
            <Link className="btn btn-primary" to={`/monitors/${created.id}`}>
              Open monitor
            </Link>
            <button type="button" className="btn btn-secondary" onClick={resetForm}>
              Create another monitor
            </button>
            <Link className="btn btn-ghost" to="/">
              Back to dashboard
            </Link>
          </div>
        </section>
      </div>
    );
  }

  return (
    <div className="page-stack">
      <div className="page-heading">
        <div>
          <p className="eyebrow">Monitors</p>
          <h1>New monitor</h1>
          <p className="muted">
            Define how often a job should check in and how much grace it gets before an alert.
          </p>
        </div>
        <Link className="btn btn-ghost" to="/">
          Back to dashboard
        </Link>
      </div>

      <form className="card form-card" onSubmit={(event) => void handleSubmit(event)} noValidate>
        {formError ? <ErrorBanner message={formError} /> : null}

        <fieldset className="form-section">
          <legend>Basics</legend>
          <div className="field">
            <label className="field-label" htmlFor="monitor-name">
              Name
            </label>
            <input
              id="monitor-name"
              name="name"
              type="text"
              required
              maxLength={100}
              placeholder="Nightly database backup"
              value={name}
              onChange={(event) => setName(event.target.value)}
              autoComplete="off"
            />
            <p className="field-hint">Up to 100 characters. Shown on the dashboard and in emails.</p>
          </div>
          <div className="field">
            <label className="field-label" htmlFor="monitor-description">
              Description <span className="optional">(optional)</span>
            </label>
            <textarea
              id="monitor-description"
              name="description"
              rows={3}
              maxLength={1000}
              placeholder="What this job does and where it runs"
              value={description}
              onChange={(event) => setDescription(event.target.value)}
            />
          </div>
        </fieldset>

        <fieldset className="form-section">
          <legend>Schedule</legend>
          <div className="form-grid">
            <DurationInput
              label="Interval"
              amount={intervalAmount}
              unit={intervalUnit}
              onAmountChange={setIntervalAmount}
              onUnitChange={setIntervalUnit}
              minSeconds={INTERVAL_MIN_SECONDS}
              maxSeconds={INTERVAL_MAX_SECONDS}
              hint="Expected time between runs. After a success or failure heartbeat, the next deadline is interval + grace."
              error={intervalError}
            />
            <DurationInput
              label="Grace period"
              amount={graceAmount}
              unit={graceUnit}
              onAmountChange={setGraceAmount}
              onUnitChange={setGraceUnit}
              minSeconds={GRACE_MIN_SECONDS}
              maxSeconds={GRACE_MAX_SECONDS}
              hint="Extra time after the interval before a missing run is marked late."
              error={graceError}
            />
          </div>
          <p className="field-hint">
            A never-run monitor becomes late at creation time + interval + grace. A running
            execution does not extend the deadline.
          </p>
        </fieldset>

        <fieldset className="form-section">
          <legend>Alerting</legend>
          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={alertsEnabled}
              onChange={(event) => setAlertsEnabled(event.target.checked)}
            />
            <span>
              <strong>Email alerts for this monitor</strong>
              <span className="field-hint">
                Sends failure, missed-run, and recovery emails to your account email, subject to
                the deployment cooldown policy.
              </span>
            </span>
          </label>
        </fieldset>

        <fieldset className="form-section">
          <legend>
            Source CIDR allowlist <span className="optional">(optional)</span>
          </legend>
          <div className="field">
            <label className="field-label" htmlFor="monitor-cidrs">
              Allowed source CIDRs
            </label>
            <textarea
              id="monitor-cidrs"
              name="allowed_source_cidrs"
              rows={3}
              placeholder={"203.0.113.0/24\n2001:db8::/32"}
              value={cidrText}
              onChange={(event) => setCidrText(event.target.value)}
              spellCheck={false}
              aria-describedby="monitor-cidrs-hint"
            />
            <p className="field-hint" id="monitor-cidrs-hint">
              One IPv4 or IPv6 CIDR per line, up to {MAX_SOURCE_CIDRS}. Leave empty to allow any
              source.
            </p>
          </div>
          <div className="alert alert-warning">
            Source filtering is defense-in-depth, not proof that a job ran on a particular
            machine. Dynamic IP addresses can change and shared NAT or proxies can share
            addresses, which may cause heartbeats to be rejected with a generic 403. The
            heartbeat secret remains the credential.
          </div>
        </fieldset>

        <div className="form-actions">
          <button type="submit" className="btn btn-primary" disabled={submitting}>
            {submitting ? "Creating monitor…" : "Create monitor"}
          </button>
          <Link className="btn btn-secondary" to="/">
            Cancel
          </Link>
        </div>
      </form>
    </div>
  );
}
