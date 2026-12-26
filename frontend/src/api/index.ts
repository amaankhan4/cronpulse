import { apiRequest } from "./client";
import type {
  DashboardSummary,
  ExecutionList,
  ExecutionStatus,
  IncidentList,
  Monitor,
  MonitorCreated,
  MonitorCreateInput,
  MonitorList,
  MonitorStatus,
  MonitorUpdateInput,
  NotificationSettings,
  NotificationSettingsUpdate,
  User,
} from "../types";

type QueryValue = string | number | null | undefined;

function withQuery(path: string, params: Record<string, QueryValue>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") {
      search.set(key, String(value));
    }
  }
  const query = search.toString();
  return query ? `${path}?${query}` : path;
}

export interface ListMonitorsOptions {
  status?: MonitorStatus | "";
  cursor?: string | null;
  limit?: number;
  signal?: AbortSignal;
}

export interface ListExecutionsOptions {
  status?: ExecutionStatus | "";
  cursor?: string | null;
  limit?: number;
  signal?: AbortSignal;
}

export interface ListIncidentsOptions {
  cursor?: string | null;
  limit?: number;
  signal?: AbortSignal;
}

export const api = {
  me(signal?: AbortSignal): Promise<User> {
    return apiRequest<User>("/auth/me", { signal });
  },

  login(email: string, password: string): Promise<User> {
    return apiRequest<User>("/auth/login", {
      method: "POST",
      body: { email, password },
    });
  },

  register(email: string, password: string): Promise<User> {
    return apiRequest<User>("/auth/register", {
      method: "POST",
      body: { email, password },
    });
  },

  logout(): Promise<void> {
    return apiRequest<void>("/auth/logout", { method: "POST" });
  },

  forgotPassword(email: string): Promise<{ message: string }> {
    return apiRequest<{ message: string }>("/auth/forgot-password", {
      method: "POST",
      body: { email },
    });
  },

  resetPassword(token: string, password: string): Promise<void> {
    return apiRequest<void>("/auth/reset-password", {
      method: "POST",
      body: { token, password },
    });
  },

  getDashboardSummary(signal?: AbortSignal): Promise<DashboardSummary> {
    return apiRequest<DashboardSummary>("/dashboard/summary", { signal });
  },

  listMonitors(options: ListMonitorsOptions = {}): Promise<MonitorList> {
    return apiRequest<MonitorList>(
      withQuery("/monitors", {
        status: options.status,
        cursor: options.cursor,
        limit: options.limit ?? 20,
      }),
      { signal: options.signal },
    );
  },

  getMonitor(monitorId: string, signal?: AbortSignal): Promise<Monitor> {
    return apiRequest<Monitor>(`/monitors/${encodeURIComponent(monitorId)}`, { signal });
  },

  createMonitor(payload: MonitorCreateInput): Promise<MonitorCreated> {
    return apiRequest<MonitorCreated>("/monitors", { method: "POST", body: payload });
  },

  updateMonitor(monitorId: string, payload: MonitorUpdateInput): Promise<Monitor> {
    return apiRequest<Monitor>(`/monitors/${encodeURIComponent(monitorId)}`, {
      method: "PATCH",
      body: payload,
    });
  },

  pauseMonitor(monitorId: string): Promise<Monitor> {
    return apiRequest<Monitor>(`/monitors/${encodeURIComponent(monitorId)}/pause`, {
      method: "POST",
    });
  },

  resumeMonitor(monitorId: string): Promise<Monitor> {
    return apiRequest<Monitor>(`/monitors/${encodeURIComponent(monitorId)}/resume`, {
      method: "POST",
    });
  },

  rotateHeartbeat(monitorId: string): Promise<MonitorCreated> {
    return apiRequest<MonitorCreated>(
      `/monitors/${encodeURIComponent(monitorId)}/rotate-heartbeat`,
      { method: "POST" },
    );
  },

  deleteMonitor(monitorId: string): Promise<void> {
    return apiRequest<void>(`/monitors/${encodeURIComponent(monitorId)}`, {
      method: "DELETE",
    });
  },

  listExecutions(monitorId: string, options: ListExecutionsOptions = {}): Promise<ExecutionList> {
    return apiRequest<ExecutionList>(
      withQuery(`/monitors/${encodeURIComponent(monitorId)}/executions`, {
        status: options.status,
        cursor: options.cursor,
        limit: options.limit ?? 20,
      }),
      { signal: options.signal },
    );
  },

  listIncidents(monitorId: string, options: ListIncidentsOptions = {}): Promise<IncidentList> {
    return apiRequest<IncidentList>(
      withQuery(`/monitors/${encodeURIComponent(monitorId)}/incidents`, {
        cursor: options.cursor,
        limit: options.limit ?? 20,
      }),
      { signal: options.signal },
    );
  },

  getNotificationSettings(signal?: AbortSignal): Promise<NotificationSettings> {
    return apiRequest<NotificationSettings>("/settings/notifications", { signal });
  },

  updateNotificationSettings(
    payload: NotificationSettingsUpdate,
  ): Promise<NotificationSettings> {
    return apiRequest<NotificationSettings>("/settings/notifications", {
      method: "PATCH",
      body: payload,
    });
  },
};
