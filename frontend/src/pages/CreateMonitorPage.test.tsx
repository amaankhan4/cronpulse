import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import App from "../App";
import { installFetch, jsonResponse, type MockRequest } from "../test/apiMock";
import { makeCreatedMonitor, makeMonitor, testUser } from "../test/fixtures";

const SECRET_URL = "http://localhost:8000/api/v1/hb/cp_hb_one_time_secret_token";

describe("CreateMonitorPage", () => {
  it("creates a monitor and reveals the heartbeat URL only once", async () => {
    const user = userEvent.setup();
    document.cookie = "cronpulse_csrf=csrf-token; path=/";
    window.history.replaceState({}, "", "/monitors/new");

    const requests: MockRequest[] = [];
    installFetch((request) => {
      requests.push(request);
      const key = `${request.method} ${request.url.pathname}`;
      if (key === "GET /api/v1/auth/me") {
        return jsonResponse(testUser);
      }
      if (key === "POST /api/v1/monitors") {
        const body = request.body as Record<string, unknown>;
        return jsonResponse(
          {
            ...makeCreatedMonitor({
              name: String(body.name),
              description: body.description as string | null,
              interval_seconds: Number(body.interval_seconds),
              grace_seconds: Number(body.grace_seconds),
              alerts_enabled: Boolean(body.alerts_enabled),
              allowed_source_cidrs: body.allowed_source_cidrs as string[],
              status: "pending",
              next_due_at: "2026-12-25T03:11:00Z",
              last_heartbeat_at: null,
            }),
            heartbeat_url: SECRET_URL,
          },
          201,
        );
      }
      return jsonResponse({ error: { code: "unexpected", message: key } }, 500);
    });

    render(<App />);

    expect(
      await screen.findByRole("heading", { level: 1, name: "New monitor" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Dynamic IP addresses can change and shared NAT or proxies/i),
    ).toBeInTheDocument();

    await user.type(screen.getByLabelText("Name"), "Nightly backup custom");
    await user.type(
      screen.getByLabelText(/^Description/),
      "Copies the production database",
    );
    const intervalInput = screen.getByLabelText("Interval");
    await user.clear(intervalInput);
    await user.type(intervalInput, "10");
    const graceInput = screen.getByLabelText("Grace period");
    await user.clear(graceInput);
    await user.type(graceInput, "30");
    await user.selectOptions(screen.getByLabelText("Grace period unit"), "1");
    await user.click(screen.getByRole("checkbox", { name: /Email alerts for this monitor/i }));
    await user.type(
      screen.getByLabelText("Allowed source CIDRs"),
      " 203.0.113.0/24 \n2001:db8::/32\n",
    );

    await user.click(screen.getByRole("button", { name: "Create monitor" }));

    expect(
      await screen.findByRole("heading", { level: 1, name: "Nightly backup custom" }),
    ).toBeInTheDocument();
    const secretInput = await screen.findByDisplayValue(SECRET_URL);
    expect(secretInput).toHaveAttribute("readonly");
    expect(screen.getByText(/Shown only once/i)).toBeInTheDocument();
    expect(screen.getAllByText(/CronPulse stores only a hash/i).length).toBeGreaterThan(0);

    const createRequest = requests.find(
      (request) => request.method === "POST" && request.url.pathname === "/api/v1/monitors",
    );
    expect(createRequest).toBeDefined();
    expect(createRequest?.body).toEqual({
      name: "Nightly backup custom",
      description: "Copies the production database",
      interval_seconds: 600,
      grace_seconds: 30,
      alerts_enabled: false,
      allowed_source_cidrs: ["203.0.113.0/24", "2001:db8::/32"],
    });
    expect(createRequest?.headers.get("X-CSRF-Token")).toBe("csrf-token");

    // The one-time secret is held only in component state, never persisted.
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
    expect(document.cookie).not.toContain("cp_hb_one_time_secret_token");
    expect(JSON.stringify({ ...localStorage })).not.toContain(SECRET_URL);
    expect(JSON.stringify({ ...sessionStorage })).not.toContain(SECRET_URL);

    expect(screen.getByRole("link", { name: "Open monitor" })).toHaveAttribute(
      "href",
      `/monitors/${makeMonitor().id}`,
    );
    expect(screen.getByRole("link", { name: "Back to dashboard" })).toHaveAttribute("href", "/");

    await user.click(screen.getByRole("button", { name: "Create another monitor" }));
    expect(screen.queryByDisplayValue(SECRET_URL)).not.toBeInTheDocument();
    expect(
      screen.getByRole("heading", { level: 1, name: "New monitor" }),
    ).toBeInTheDocument();
  });

  it("validates required fields and duration bounds before calling the API", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/monitors/new");
    const requests: MockRequest[] = [];

    installFetch((request) => {
      requests.push(request);
      if (request.method === "GET" && request.url.pathname === "/api/v1/auth/me") {
        return jsonResponse(testUser);
      }
      return jsonResponse({ error: { code: "unexpected", message: "unexpected" } }, 500);
    });

    render(<App />);
    await screen.findByRole("heading", { level: 1, name: "New monitor" });

    await user.click(screen.getByRole("button", { name: "Create monitor" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Monitor name is required.");

    await user.type(screen.getByLabelText("Name"), "Broken schedule");
    const intervalInput = screen.getByLabelText("Interval");
    await user.clear(intervalInput);
    await user.type(intervalInput, "1");
    await user.selectOptions(screen.getByLabelText("Interval unit"), "1");
    await user.click(screen.getByRole("button", { name: "Create monitor" }));

    expect(screen.getByText("Interval must be at least 10 seconds.")).toBeInTheDocument();
    expect(
      requests.some(
        (request) => request.method === "POST" && request.url.pathname === "/api/v1/monitors",
      ),
    ).toBe(false);
  });
});
