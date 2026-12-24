import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import App from "../App";
import {
  errorResponse,
  installFetch,
  jsonResponse,
  type MockRequest,
} from "../test/apiMock";
import { makeNotificationSettings, testUser } from "../test/fixtures";
import type { NotificationSettingsUpdate } from "../types";

describe("NotificationSettingsPage", () => {
  it("displays delivery policy and updates per-monitor and bulk toggles", async () => {
    const user = userEvent.setup();
    document.cookie = "cronpulse_csrf=settings-csrf; path=/";
    window.history.replaceState({}, "", "/settings/notifications");
    let settings = makeNotificationSettings();
    const requests: MockRequest[] = [];

    installFetch((request) => {
      requests.push(request);
      const key = `${request.method} ${request.url.pathname}`;
      if (key === "GET /api/v1/auth/me") {
        return jsonResponse(testUser);
      }
      if (key === "GET /api/v1/settings/notifications") {
        return jsonResponse(settings);
      }
      if (key === "PATCH /api/v1/settings/notifications") {
        const body = request.body as NotificationSettingsUpdate;
        if (body.alerts_enabled !== undefined) {
          settings = {
            ...settings,
            monitors: settings.monitors.map((monitor) => ({
              ...monitor,
              alerts_enabled: body.alerts_enabled as boolean,
            })),
          };
        }
        if (body.monitors) {
          const updates = new Map(body.monitors.map((item) => [item.id, item.alerts_enabled]));
          settings = {
            ...settings,
            monitors: settings.monitors.map((monitor) => ({
              ...monitor,
              alerts_enabled: updates.get(monitor.id) ?? monitor.alerts_enabled,
            })),
          };
        }
        return jsonResponse(settings);
      }
      return errorResponse(500, "unexpected", `Unexpected ${key}`);
    });

    render(<App />);

    expect(
      await screen.findByRole("heading", { level: 1, name: "Notification settings" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Development email backend \(console\)/i),
    ).toBeInTheDocument();
    expect(screen.getByText("Console (development)")).toBeInTheDocument();
    expect(screen.getByText("5 minutes")).toBeInTheDocument();
    expect(screen.getByText("No")).toBeInTheDocument();

    const backupSwitch = screen.getByRole("switch", { name: "Alerts for Nightly backup" });
    const syncSwitch = screen.getByRole("switch", { name: "Alerts for Hourly sync" });
    expect(backupSwitch).toBeChecked();
    expect(syncSwitch).not.toBeChecked();

    const enableAll = screen.getByRole("button", { name: "Enable all alerts" });
    const disableAll = screen.getByRole("button", { name: "Disable all alerts" });
    expect(enableAll).toBeEnabled();
    expect(disableAll).toBeEnabled();

    await user.click(backupSwitch);

    await waitFor(() => expect(backupSwitch).not.toBeChecked());
    await waitFor(() =>
      expect(enableAll).toBeEnabled(),
    );
    expect(disableAll).toBeDisabled();
    expect(screen.getByRole("status")).toHaveTextContent("Notification settings updated.");

    const singleToggleRequest = requests.find(
      (request) =>
        request.method === "PATCH" &&
        request.url.pathname === "/api/v1/settings/notifications",
    );
    expect(singleToggleRequest?.body).toEqual({
      monitors: [{ id: settings.monitors[0]?.id, alerts_enabled: false }],
    });
    expect(singleToggleRequest?.headers.get("X-CSRF-Token")).toBe("settings-csrf");

    await user.click(enableAll);

    await waitFor(() => expect(backupSwitch).toBeChecked());
    await waitFor(() => expect(syncSwitch).toBeChecked());
    await waitFor(() => expect(enableAll).toBeDisabled());
    expect(disableAll).toBeEnabled();

    const patchRequests = requests.filter(
      (request) =>
        request.method === "PATCH" &&
        request.url.pathname === "/api/v1/settings/notifications",
    );
    expect(patchRequests[1]?.body).toEqual({ alerts_enabled: true });
    expect(patchRequests[1]?.headers.get("X-CSRF-Token")).toBe("settings-csrf");
  });
});
