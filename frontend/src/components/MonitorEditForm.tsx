import { useState, type FormEvent } from "react";

import { api } from "../api";
import { errorMessage } from "../api/client";
import {
  GRACE_MAX_SECONDS,
  GRACE_MIN_SECONDS,
  INTERVAL_MAX_SECONDS,
  INTERVAL_MIN_SECONDS,
  MAX_SOURCE_CIDRS,
  parseCidrLines,
  parseDuration,
  splitDuration,
  type TimeUnit,
} from "../lib/schedule";
import type { Monitor } from "../types";
import { DurationInput } from "./DurationInput";
import { ErrorBanner } from "./Feedback";

export function MonitorEditForm({
  monitor,
  onUpdated,
}: {
  monitor: Monitor;
  onUpdated: (monitor: Monitor) => void;
}) {
  const initialInterval = splitDuration(monitor.interval_seconds);
  const initialGrace = splitDuration(monitor.grace_seconds);
  const [name, setName] = useState(monitor.name);
  const [description, setDescription] = useState(monitor.description ?? "");
  const [intervalAmount, setIntervalAmount] = useState(initialInterval.amount);
  const [intervalUnit, setIntervalUnit] = useState<TimeUnit>(initialInterval.unit);
  const [graceAmount, setGraceAmount] = useState(initialGrace.amount);
  const [graceUnit, setGraceUnit] = useState<TimeUnit>(initialGrace.unit);
  const [alertsEnabled, setAlertsEnabled] = useState(monitor.alerts_enabled);
  const [cidrText, setCidrText] = useState(monitor.allowed_source_cidrs.join("\n"));
  const [formError, setFormError] = useState<string | null>(null);
  const [intervalError, setIntervalError] = useState<string | null>(null);
  const [graceError, setGraceError] = useState<string | null>(null);
  const [savedMessage, setSavedMessage] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  function resetFromMonitor() {
    const interval = splitDuration(monitor.interval_seconds);
    const grace = splitDuration(monitor.grace_seconds);
    setName(monitor.name);
    setDescription(monitor.description ?? "");
    setIntervalAmount(interval.amount);
    setIntervalUnit(interval.unit);
    setGraceAmount(grace.amount);
    setGraceUnit(grace.unit);
    setAlertsEnabled(monitor.alerts_enabled);
    setCidrText(monitor.allowed_source_cidrs.join("\n"));
    setFormError(null);
    setIntervalError(null);
    setGraceError(null);
    setSavedMessage(null);
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError(null);
    setIntervalError(null);
    setGraceError(null);
    setSavedMessage(null);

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

    setSaving(true);
    try {
      const updated = await api.updateMonitor(monitor.id, {
        name: name.trim(),
        description: description.trim() ? description.trim() : null,
        interval_seconds: interval.seconds,
        grace_seconds: grace.seconds,
        alerts_enabled: alertsEnabled,
        allowed_source_cidrs: cidrs,
      });
      setSavedMessage("Changes saved.");
      onUpdated(updated);
    } catch (caught) {
      setFormError(errorMessage(caught));
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="form-card" onSubmit={(event) => void handleSubmit(event)} noValidate>
      {formError ? <ErrorBanner message={formError} /> : null}
      {savedMessage ? (
        <p className="alert alert-success" role="status">
          {savedMessage}
        </p>
      ) : null}

      <div className="field">
        <label className="field-label" htmlFor="edit-monitor-name">
          Name
        </label>
        <input
          id="edit-monitor-name"
          name="name"
          type="text"
          required
          maxLength={100}
          value={name}
          onChange={(event) => setName(event.target.value)}
          autoComplete="off"
        />
      </div>
      <div className="field">
        <label className="field-label" htmlFor="edit-monitor-description">
          Description <span className="optional">(optional)</span>
        </label>
        <textarea
          id="edit-monitor-description"
          name="description"
          rows={3}
          maxLength={1000}
          value={description}
          onChange={(event) => setDescription(event.target.value)}
        />
      </div>

      <div className="form-grid">
        <DurationInput
          label="Interval"
          amount={intervalAmount}
          unit={intervalUnit}
          onAmountChange={setIntervalAmount}
          onUnitChange={setIntervalUnit}
          minSeconds={INTERVAL_MIN_SECONDS}
          maxSeconds={INTERVAL_MAX_SECONDS}
          hint="Changing the schedule resets the deadline for pending or healthy monitors."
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

      <label className="checkbox-row">
        <input
          type="checkbox"
          checked={alertsEnabled}
          onChange={(event) => setAlertsEnabled(event.target.checked)}
        />
        <span>
          <strong>Email alerts for this monitor</strong>
          <span className="field-hint">
            Controls future failure, missed-run, and recovery emails only.
          </span>
        </span>
      </label>

      <div className="field">
        <label className="field-label" htmlFor="edit-monitor-cidrs">
          Allowed source CIDRs <span className="optional">(optional)</span>
        </label>
        <textarea
          id="edit-monitor-cidrs"
          name="allowed_source_cidrs"
          rows={3}
          placeholder={"203.0.113.0/24\n2001:db8::/32"}
          value={cidrText}
          onChange={(event) => setCidrText(event.target.value)}
          spellCheck={false}
          aria-describedby="edit-monitor-cidrs-hint"
        />
        <p className="field-hint" id="edit-monitor-cidrs-hint">
          One IPv4 or IPv6 CIDR per line, up to {MAX_SOURCE_CIDRS}. Leave empty to allow any
          source.
        </p>
      </div>
      <div className="alert alert-warning">
        Source filtering is defense-in-depth, not proof that a job ran on a particular machine.
        Dynamic IP addresses can change and shared NAT or proxies can share addresses, which may
        cause heartbeats to be rejected with a generic 403. The heartbeat secret remains the
        credential.
      </div>

      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={saving}>
          {saving ? "Saving…" : "Save changes"}
        </button>
        <button
          type="button"
          className="btn btn-secondary"
          onClick={resetFromMonitor}
          disabled={saving}
        >
          Discard changes
        </button>
      </div>
    </form>
  );
}
