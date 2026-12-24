import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { ExecutionHistory } from "./ExecutionHistory";
import { errorResponse, installFetch, jsonResponse, type MockRequest } from "../test/apiMock";
import { makeExecution } from "../test/fixtures";

function execution(id: string, overrides: Parameters<typeof makeExecution>[0] = {}) {
  return makeExecution({ execution_id: id, ...overrides });
}

describe("ExecutionHistory", () => {
  it("filters executions and paginates with cursors", async () => {
    const user = userEvent.setup();
    const requests: MockRequest[] = [];
    const basePath = "/api/v1/monitors/mon-1/executions";

    installFetch((request) => {
      requests.push(request);
      if (request.method !== "GET" || request.url.pathname !== basePath) {
        return errorResponse(500, "unexpected", "Unexpected request");
      }
      const cursor = request.url.searchParams.get("cursor");
      const status = request.url.searchParams.get("status");
      if (status === "failed") {
        return jsonResponse({
          items: [execution("exec-filtered", { status: "failed", failure_message: "Filtered failure" })],
          next_cursor: null,
        });
      }
      if (cursor === "cursor-two") {
        return jsonResponse({
          items: [
            execution("exec-3", {
              status: "abandoned",
              completed_at: "2026-12-24T03:10:00Z",
              failure_message: "Missed deadline",
            }),
          ],
          next_cursor: null,
        });
      }
      return jsonResponse({
        items: [
          execution("exec-1"),
          execution("exec-2", { status: "failed", failure_message: "Timeout" }),
        ],
        next_cursor: "cursor-two",
      });
    });

    render(<ExecutionHistory monitorId="mon-1" refreshKey={0} />);

    expect(await screen.findByText("Timeout")).toBeInTheDocument();
    expect(screen.getByText("exec-1")).toBeInTheDocument();
    expect(requests[0]?.url.search).toBe("?limit=20");

    await user.click(screen.getByRole("button", { name: "Load more executions" }));

    expect(await screen.findByText("Missed deadline")).toBeInTheDocument();
    expect(screen.getByText("exec-1")).toBeInTheDocument();
    expect(requests[1]?.url.search).toBe("?cursor=cursor-two&limit=20");
    expect(screen.queryByRole("button", { name: "Load more executions" })).not.toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Filter executions by status"), "failed");

    expect(await screen.findByText("Filtered failure")).toBeInTheDocument();
    expect(screen.queryByText("Timeout")).not.toBeInTheDocument();
    expect(screen.queryByText("Missed deadline")).not.toBeInTheDocument();
    expect(requests[2]?.url.search).toBe("?status=failed&limit=20");
  });

  it("shows an error state and retries", async () => {
    const user = userEvent.setup();
    let calls = 0;

    installFetch(() => {
      calls += 1;
      if (calls === 1) {
        return errorResponse(500, "internal_error", "History unavailable.");
      }
      return jsonResponse({
        items: [execution("exec-recovered")],
        next_cursor: null,
      });
    });

    render(<ExecutionHistory monitorId="mon-1" refreshKey={0} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("History unavailable.");
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("exec-recovered")).toBeInTheDocument();
  });
});
