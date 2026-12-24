import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import App from "../App";
import {
  emptyResponse,
  errorResponse,
  installFetch,
  jsonResponse,
  type MockRequest,
} from "../test/apiMock";
import { makeMonitor, makeSummary, testUser } from "../test/fixtures";

const ROTATED_URL = "http://localhost:8000/api/v1/hb/cp_hb_rotated_secret_token";

describe("MonitorDetailPage", () => {
  it("edits, rotates, pauses, resumes, and deletes a monitor", async () => {
    const user = userEvent.setup();
    document.cookie = "cronpulse_csrf=detail-csrf; path=/";
    let monitor = makeMonitor();
    const monitorBase = `/api/v1/monitors/${monitor.id}`;
    window.history.replaceState({}, "", monitorBase.replace("/api/v1", ""));
    const requests: MockRequest[] = [];

    installFetch((request) => {
      requests.push(request);
      const key = `${request.method} ${request.url.pathname}`;
      if (key === "GET /api/v1/auth/me") {
        return jsonResponse(testUser);
      }
      if (key === `GET ${monitorBase}`) {
        return jsonResponse(monitor);
      }
      if (key === `GET ${monitorBase}/executions`) {
        return jsonResponse({ items: [], next_cursor: null });
      }
      if (key === `GET ${monitorBase}/incidents`) {
        return jsonResponse({ items: [], next_cursor: null });
      }
      if (key === `PATCH ${monitorBase}`) {
        const body = request.body as Record<string, unknown>;
        monitor = {
          ...monitor,
          name: typeof body.name === "string" ? body.name : monitor.name,
          description: (body.description as string | null) ?? monitor.description,
          interval_seconds: Number(body.interval_seconds ?? monitor.interval_seconds),
          grace_seconds: Number(body.grace_seconds ?? monitor.grace_seconds),
          alerts_enabled: Boolean(body.alerts_enabled ?? monitor.alerts_enabled),
          allowed_source_cidrs: (body.allowed_source_cidrs as string[]) ?? monitor.allowed_source_cidrs,
          updated_at: "2026-12-25T05:00:00Z",
        };
        return jsonResponse(monitor);
      }
      if (key === `POST ${monitorBase}/rotate-heartbeat`) {
        return jsonResponse({ ...monitor, heartbeat_url: ROTATED_URL });
      }
      if (key === `POST ${monitorBase}/pause`) {
        monitor = {
          ...monitor,
          status: "paused",
          paused_at: "2026-12-25T05:01:00Z",
          next_due_at: null,
        };
        return jsonResponse(monitor);
      }
      if (key === `POST ${monitorBase}/resume`) {
        monitor = {
          ...monitor,
          status: "pending",
          paused_at: null,
          next_due_at: "2026-12-25T05:07:00Z",
        };
        return jsonResponse(monitor);
      }
      if (key === `DELETE ${monitorBase}`) {
        return emptyResponse(204);
      }
      if (key === "GET /api/v1/dashboard/summary") {
        return jsonResponse(
          makeSummary({
            counts: { total: 0, healthy: 0, late: 0, failed: 0, pending: 0, paused: 0 },
            active_incidents: 0,
            recent_executions: [],
          }),
        );
      }
      if (key === "GET /api/v1/monitors") {
        return jsonResponse({ items: [], next_cursor: null });
      }
      return errorResponse(500, "unexpected", `Unexpected ${key}`);
    });

    render(<App />);

    expect(
      await screen.findByRole("heading", { level: 1, name: "Nightly backup" }),
    ).toBeInTheDocument();
    expect(
      screen.getAllByText(/Dynamic IPs and shared NAT can cause heartbeats/i).length,
    ).toBeGreaterThan(0);

    // Edit
    const nameInput = screen.getByLabelText("Name");
    await user.clear(nameInput);
    await user.type(nameInput, "Renamed backup");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(
      await screen.findByRole("heading", { level: 1, name: "Renamed backup" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Changes saved.")).toBeInTheDocument();
    const patchRequest = requests.find(
      (request) => request.method === "PATCH" && request.url.pathname === monitorBase,
    );
    expect(patchRequest?.body).toEqual({
      name: "Renamed backup",
      description: "Copies the production database to object storage.",
      interval_seconds: 300,
      grace_seconds: 60,
      alerts_enabled: true,
      allowed_source_cidrs: ["203.0.113.0/24"],
    });

    // Rotate
    await user.click(screen.getByRole("button", { name: "Rotate heartbeat" }));
    expect(
      screen.getByRole("heading", { name: "Rotate heartbeat URL?" }),
    ).toBeInTheDocument();
    expect(
      requests.some(
        (request) =>
          request.method === "POST" && request.url.pathname === `${monitorBase}/rotate-heartbeat`,
      ),
    ).toBe(false);
    await user.click(screen.getByRole("button", { name: "Confirm rotation" }));
    expect(await screen.findByDisplayValue(ROTATED_URL)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "New heartbeat URL" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /hide URL/i }));
    expect(screen.queryByDisplayValue(ROTATED_URL)).not.toBeInTheDocument();

    // Pause / resume
    await user.click(screen.getByRole("button", { name: "Pause monitor" }));
    expect(await screen.findByRole("button", { name: "Resume monitor" })).toBeInTheDocument();
    expect(screen.getAllByText("Paused").length).toBeGreaterThan(0);
    await user.click(screen.getByRole("button", { name: "Resume monitor" }));
    expect(await screen.findByRole("button", { name: "Pause monitor" })).toBeInTheDocument();

    // Delete with confirmation
    await user.click(screen.getByRole("button", { name: "Delete monitor" }));
    expect(screen.getByRole("heading", { name: "Delete this monitor?" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Delete permanently" }));
    expect(await screen.findByText("No monitors yet")).toBeInTheDocument();

    const unsafeRequests = requests.filter((request) => request.method !== "GET");
    expect(unsafeRequests.length).toBeGreaterThan(0);
    for (const request of unsafeRequests) {
      expect(request.headers.get("X-CSRF-Token")).toBe("detail-csrf");
    }
    expect(
      requests.some(
        (request) => request.method === "DELETE" && request.url.pathname === monitorBase,
      ),
    ).toBe(true);
  });

  it("shows a not-found state for missing monitors", async () => {
    window.history.replaceState({}, "", "/monitors/missing-id");
    installFetch((request) => {
      const key = `${request.method} ${request.url.pathname}`;
      if (key === "GET /api/v1/auth/me") {
        return jsonResponse(testUser);
      }
      return errorResponse(404, "monitor_not_found", "Monitor not found.");
    });

    render(<App />);

    expect(
      await screen.findByRole("heading", { name: "Monitor not found" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("This monitor does not exist or is not available to your account."),
    ).toBeInTheDocument();
  });
});
