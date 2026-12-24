import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { IncidentHistory } from "./IncidentHistory";
import { installFetch, jsonResponse, type MockRequest } from "../test/apiMock";
import { makeIncident } from "../test/fixtures";

describe("IncidentHistory", () => {
  it("renders open and resolved incidents and loads more pages", async () => {
    const user = userEvent.setup();
    const requests: MockRequest[] = [];
    const basePath = "/api/v1/monitors/mon-1/incidents";

    installFetch((request) => {
      requests.push(request);
      if (request.method !== "GET" || request.url.pathname !== basePath) {
        return jsonResponse({ error: { code: "unexpected", message: "Unexpected" } }, 500);
      }
      if (request.url.searchParams.get("cursor") === "incident-cursor") {
        return jsonResponse({
          items: [
            makeIncident({
              id: 2,
              kind: "missed",
              opened_at: "2026-12-23T03:00:00Z",
              resolved_at: null,
              resolution: null,
              alert_enqueued_at: null,
            }),
          ],
          next_cursor: null,
        });
      }
      return jsonResponse({
        items: [makeIncident({ id: 1, kind: "failure" })],
        next_cursor: "incident-cursor",
      });
    });

    render(<IncidentHistory monitorId="mon-1" refreshKey={0} />);

    expect(await screen.findByText("Recovered")).toBeInTheDocument();
    expect(screen.getByText("Failure")).toBeInTheDocument();
    expect(screen.getByText("Alert enqueued")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Load more incidents" }));

    expect(await screen.findByText("Missed run")).toBeInTheDocument();
    expect(screen.getByText("Open")).toBeInTheDocument();
    expect(screen.getByText("No alert")).toBeInTheDocument();
    expect(requests[1]?.url.search).toBe("?cursor=incident-cursor&limit=20");
    expect(screen.queryByRole("button", { name: "Load more incidents" })).not.toBeInTheDocument();
  });
});
