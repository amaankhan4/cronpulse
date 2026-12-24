import type {
  DashboardSummary,
  Execution,
  Incident,
  Monitor,
  MonitorCreated,
  NotificationSettings,
  User,
} from "../types";

export const testUser: User = {
  id: "00000000-0000-4000-8000-000000000001",
  email: "owner@example.com",
  created_at: "2026-12-20T10:00:00Z",
};

export function makeMonitor(overrides: Partial<Monitor> = {}): Monitor {
  return {
    id: "10000000-0000-4000-8000-000000000001",
    name: "Nightly backup",
    description: "Copies the production database to object storage.",
    interval_seconds: 300,
    grace_seconds: 60,
    status: "healthy",
    paused_at: null,
    next_due_at: "2026-12-25T03:06:00Z",
    last_heartbeat_at: "2026-12-25T03:01:00Z",
    status_changed_at: "2026-12-25T03:01:00Z",
    alerts_enabled: true,
    allowed_source_cidrs: ["203.0.113.0/24"],
    created_at: "2026-12-20T10:00:00Z",
    updated_at: "2026-12-25T03:01:00Z",
    stats: {
      success_rate_7d: 0.975,
      succeeded_7d: 39,
      failed_7d: 1,
      abandoned_7d: 0,
      missed_incidents_7d: 0,
    },
    ...overrides,
  };
}

export function makeCreatedMonitor(overrides: Partial<MonitorCreated> = {}): MonitorCreated {
  return {
    ...makeMonitor(),
    heartbeat_url: "http://localhost:8000/api/v1/hb/cp_hb_one_time_secret_token",
    // Base URL: jobs append /start, /success, or /fail.
    ...overrides,
  };
}

export function makeSummary(overrides: Partial<DashboardSummary> = {}): DashboardSummary {
  return {
    counts: {
      total: 3,
      healthy: 1,
      late: 1,
      failed: 1,
      pending: 0,
      paused: 0,
    },
    active_incidents: 2,
    recent_executions: [
      {
        execution_id: "20000000-0000-4000-8000-000000000001",
        monitor_id: "10000000-0000-4000-8000-000000000001",
        monitor_name: "Nightly backup",
        status: "succeeded",
        started_at: "2026-12-25T03:00:00Z",
        completed_at: "2026-12-25T03:01:00Z",
        duration_ms: 61000,
        failure_message: null,
        last_heartbeat_at: "2026-12-25T03:01:00Z",
      },
    ],
    ...overrides,
  };
}

export function makeExecution(overrides: Partial<Execution> = {}): Execution {
  return {
    execution_id: "20000000-0000-4000-8000-000000000001",
    status: "succeeded",
    started_at: "2026-12-25T03:00:00Z",
    completed_at: "2026-12-25T03:01:00Z",
    duration_ms: 61000,
    failure_message: null,
    last_heartbeat_at: "2026-12-25T03:01:00Z",
    created_at: "2026-12-25T03:00:00Z",
    ...overrides,
  };
}

export function makeIncident(overrides: Partial<Incident> = {}): Incident {
  return {
    id: 1,
    kind: "failure",
    opened_at: "2026-12-24T03:00:00Z",
    resolved_at: "2026-12-24T03:10:00Z",
    resolution: "recovered",
    alert_enqueued_at: "2026-12-24T03:00:01Z",
    created_at: "2026-12-24T03:00:00Z",
    ...overrides,
  };
}

export function makeNotificationSettings(
  overrides: Partial<NotificationSettings> = {},
): NotificationSettings {
  return {
    account_email: "owner@example.com",
    alert_cooldown_seconds: 300,
    email_backend: "console",
    smtp_configured: false,
    monitors: [
      {
        id: "10000000-0000-4000-8000-000000000001",
        name: "Nightly backup",
        alerts_enabled: true,
      },
      {
        id: "10000000-0000-4000-8000-000000000002",
        name: "Hourly sync",
        alerts_enabled: false,
      },
    ],
    ...overrides,
  };
}
