export interface User {
  id: string;
  email: string;
  created_at: string;
}

export type MonitorStatus = "pending" | "healthy" | "late" | "failed" | "paused";

export interface MonitorStats {
  success_rate_7d: number | null;
  succeeded_7d: number;
  failed_7d: number;
  abandoned_7d: number;
  missed_incidents_7d: number;
}

export interface Monitor {
  id: string;
  name: string;
  description: string | null;
  interval_seconds: number;
  grace_seconds: number;
  status: MonitorStatus;
  paused_at: string | null;
  next_due_at: string | null;
  last_heartbeat_at: string | null;
  status_changed_at: string;
  alerts_enabled: boolean;
  allowed_source_cidrs: string[];
  created_at: string;
  updated_at: string;
  stats: MonitorStats;
}

export interface MonitorCreated extends Monitor {
  heartbeat_url: string;
}

export interface MonitorList {
  items: Monitor[];
  next_cursor: string | null;
}

export interface MonitorCreateInput {
  name: string;
  description?: string | null;
  interval_seconds: number;
  grace_seconds: number;
  alerts_enabled?: boolean;
  allowed_source_cidrs?: string[];
}

export interface MonitorUpdateInput {
  name?: string;
  description?: string | null;
  interval_seconds?: number;
  grace_seconds?: number;
  alerts_enabled?: boolean;
  allowed_source_cidrs?: string[];
}

export type ExecutionStatus = "running" | "succeeded" | "failed" | "abandoned";

export interface Execution {
  execution_id: string;
  status: ExecutionStatus;
  started_at: string;
  completed_at: string | null;
  duration_ms: number | null;
  failure_message: string | null;
  last_heartbeat_at: string;
  created_at: string;
}

export interface ExecutionList {
  items: Execution[];
  next_cursor: string | null;
}

export type IncidentKind = "missed" | "failure";
export type IncidentResolution = "recovered" | "paused";

export interface Incident {
  id: number;
  kind: IncidentKind;
  opened_at: string;
  resolved_at: string | null;
  resolution: IncidentResolution | null;
  alert_enqueued_at: string | null;
  created_at: string;
}

export interface IncidentList {
  items: Incident[];
  next_cursor: string | null;
}

export interface DashboardCounts {
  total: number;
  healthy: number;
  late: number;
  failed: number;
  pending: number;
  paused: number;
}

export interface DashboardRecentExecution {
  execution_id: string;
  monitor_id: string;
  monitor_name: string;
  status: ExecutionStatus;
  started_at: string;
  completed_at: string | null;
  duration_ms: number | null;
  failure_message: string | null;
  last_heartbeat_at: string;
}

export interface DashboardSummary {
  counts: DashboardCounts;
  active_incidents: number;
  recent_executions: DashboardRecentExecution[];
}

export interface MonitorAlertSetting {
  id: string;
  name: string;
  alerts_enabled: boolean;
}

export interface NotificationSettings {
  account_email: string;
  alert_cooldown_seconds: number;
  email_backend: "console" | "smtp";
  smtp_configured: boolean;
  monitors: MonitorAlertSetting[];
}

export interface NotificationSettingsUpdate {
  alerts_enabled?: boolean;
  monitors?: Array<{ id: string; alerts_enabled: boolean }>;
}
