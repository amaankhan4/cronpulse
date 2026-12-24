import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import App from "./App";
import {
  emptyResponse,
  errorResponse,
  installFetch,
  jsonResponse,
  type MockRequest,
} from "./test/apiMock";
import { makeMonitor, makeSummary, testUser } from "./test/fixtures";

const EMPTY_SUMMARY = makeSummary({
  counts: { total: 0, healthy: 0, late: 0, failed: 0, pending: 0, paused: 0 },
  active_incidents: 0,
  recent_executions: [],
});

describe("App authentication and dashboard", () => {
  it("redirects unauthenticated users to sign in, then loads the dashboard", async () => {
    const user = userEvent.setup();
    document.cookie = "cronpulse_csrf=csrf-login-token; path=/";
    window.history.replaceState({}, "", "/");
    const requests: MockRequest[] = [];

    installFetch((request) => {
      requests.push(request);
      const key = `${request.method} ${request.url.pathname}`;
      if (key === "GET /api/v1/auth/me") {
        return errorResponse(401, "unauthenticated", "Authentication required.");
      }
      if (key === "POST /api/v1/auth/login") {
        return jsonResponse(testUser);
      }
      if (key === "GET /api/v1/dashboard/summary") {
        return jsonResponse(EMPTY_SUMMARY);
      }
      if (key === "GET /api/v1/monitors") {
        return jsonResponse({ items: [], next_cursor: null });
      }
      return errorResponse(500, "unexpected", `Unexpected ${key}`);
    });

    render(<App />);

    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByText("Overview")).not.toBeInTheDocument();

    await user.type(screen.getByLabelText("Email"), "owner@example.com");
    await user.type(screen.getByLabelText("Password"), "correct horse battery staple");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByText("No monitors yet")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Overview" })).toBeInTheDocument();
    expect(screen.getByText("owner@example.com")).toBeInTheDocument();

    const loginRequest = requests.find(
      (request) => request.method === "POST" && request.url.pathname === "/api/v1/auth/login",
    );
    expect(loginRequest?.body).toEqual({
      email: "owner@example.com",
      password: "correct horse battery staple",
    });
    expect(loginRequest?.headers.get("X-CSRF-Token")).toBe("csrf-login-token");
    expect(screen.getByText("Create your first monitor")).toBeInTheDocument();
  });

  it("validates registration confirmation and creates an account", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/register");
    const requests: MockRequest[] = [];

    installFetch((request) => {
      requests.push(request);
      const key = `${request.method} ${request.url.pathname}`;
      if (key === "GET /api/v1/auth/me") {
        return errorResponse(401, "unauthenticated", "Authentication required.");
      }
      if (key === "POST /api/v1/auth/register") {
        return jsonResponse(testUser, 201);
      }
      if (key === "GET /api/v1/dashboard/summary") {
        return jsonResponse(EMPTY_SUMMARY);
      }
      if (key === "GET /api/v1/monitors") {
        return jsonResponse({ items: [], next_cursor: null });
      }
      return errorResponse(500, "unexpected", `Unexpected ${key}`);
    });

    render(<App />);
    expect(
      await screen.findByRole("heading", { name: "Create your account" }),
    ).toBeInTheDocument();

    await user.type(screen.getByLabelText("Email"), "new.user@example.com");
    await user.type(screen.getByLabelText("Password"), "correct horse battery");
    await user.type(screen.getByLabelText("Confirm password"), "different password");
    await user.click(screen.getByRole("button", { name: "Create account" }));

    expect(screen.getByRole("alert")).toHaveTextContent("Passwords do not match.");
    expect(requests.some((request) => request.url.pathname === "/api/v1/auth/register")).toBe(
      false,
    );

    await user.clear(screen.getByLabelText("Confirm password"));
    await user.type(screen.getByLabelText("Confirm password"), "correct horse battery");
    await user.click(screen.getByRole("button", { name: "Create account" }));

    expect(await screen.findByText("No monitors yet")).toBeInTheDocument();
    const registerRequest = requests.find(
      (request) => request.method === "POST" && request.url.pathname === "/api/v1/auth/register",
    );
    expect(registerRequest?.body).toEqual({
      email: "new.user@example.com",
      password: "correct horse battery",
    });
  });

  it("renders summary counts, monitors, and escapes untrusted text", async () => {
    const user = userEvent.setup();
    document.cookie = "cronpulse_csrf=csrf-token; path=/";
    window.history.replaceState({}, "", "/");
    const xssPayload = '<img src=x onerror="window.__xss=1">';
    const monitor = makeMonitor();
    const summary = makeSummary({
      counts: { total: 7, healthy: 3, late: 2, failed: 1, pending: 4, paused: 5 },
      active_incidents: 6,
      recent_executions: [
        {
          execution_id: "20000000-0000-4000-8000-000000000001",
          monitor_id: monitor.id,
          monitor_name: monitor.name,
          status: "failed",
          started_at: "2026-12-25T03:00:00Z",
          completed_at: "2026-12-25T03:01:00Z",
          duration_ms: 61000,
          failure_message: xssPayload,
          last_heartbeat_at: "2026-12-25T03:01:00Z",
        },
      ],
    });
    const requests: MockRequest[] = [];

    installFetch((request) => {
      requests.push(request);
      const key = `${request.method} ${request.url.pathname}`;
      if (key === "GET /api/v1/auth/me") {
        return jsonResponse(testUser);
      }
      if (key === "GET /api/v1/dashboard/summary") {
        return jsonResponse(summary);
      }
      if (key === "GET /api/v1/monitors") {
        return jsonResponse({ items: [monitor], next_cursor: null });
      }
      if (key === "POST /api/v1/auth/logout") {
        return emptyResponse(204);
      }
      return errorResponse(500, "unexpected", `Unexpected ${key}`);
    });

    render(<App />);

    expect((await screen.findAllByText("Nightly backup")).length).toBeGreaterThan(0);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    const summarySection = screen.getByRole("region", { name: "Monitor summary" });
    const statCard = (label: string) => {
      const card = within(summarySection).getByText(label).closest(".stat-card");
      expect(card).not.toBeNull();
      return card as HTMLElement;
    };
    expect(within(statCard("Total monitors")).getByText("7")).toBeInTheDocument();
    expect(within(statCard("Healthy")).getByText("3")).toBeInTheDocument();
    expect(within(statCard("Late")).getByText("2")).toBeInTheDocument();
    expect(within(statCard("Failed")).getByText("1")).toBeInTheDocument();
    expect(within(statCard("Pending")).getByText("4")).toBeInTheDocument();
    expect(within(statCard("Paused")).getByText("5")).toBeInTheDocument();
    expect(within(statCard("Active incidents")).getByText("6")).toBeInTheDocument();

    expect(screen.getByText("97.5%")).toBeInTheDocument();
    const monitorLinks = screen.getAllByRole("link", { name: "Nightly backup" });
    expect(monitorLinks.length).toBeGreaterThan(0);
    for (const link of monitorLinks) {
      expect(link).toHaveAttribute("href", `/monitors/${monitor.id}`);
    }
    expect(screen.getAllByText(xssPayload).length).toBeGreaterThan(0);
    expect(document.querySelector("img")).toBeNull();
    expect((window as unknown as { __xss?: number }).__xss).toBeUndefined();

    await user.click(screen.getByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    const logoutRequest = requests.find(
      (request) => request.method === "POST" && request.url.pathname === "/api/v1/auth/logout",
    );
    expect(logoutRequest?.headers.get("X-CSRF-Token")).toBe("csrf-token");
  });

  it("shows a dashboard error and recovers on retry", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/");
    let summaryAttempts = 0;

    installFetch((request) => {
      const key = `${request.method} ${request.url.pathname}`;
      if (key === "GET /api/v1/auth/me") {
        return jsonResponse(testUser);
      }
      if (key === "GET /api/v1/dashboard/summary") {
        summaryAttempts += 1;
        if (summaryAttempts === 1) {
          return errorResponse(500, "internal_error", "Database unavailable.");
        }
        return jsonResponse(EMPTY_SUMMARY);
      }
      if (key === "GET /api/v1/monitors") {
        return jsonResponse({ items: [], next_cursor: null });
      }
      return errorResponse(500, "unexpected", `Unexpected ${key}`);
    });

    render(<App />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Database unavailable.");
    await user.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => expect(screen.getByText("No monitors yet")).toBeInTheDocument());
    expect(screen.queryByText("Database unavailable.")).not.toBeInTheDocument();
    expect(summaryAttempts).toBe(2);
  });
});
