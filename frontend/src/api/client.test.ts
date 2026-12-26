import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  apiRequest,
  errorMessage,
  getCsrfToken,
  setUnauthorizedHandler,
} from "./client";

afterEach(() => {
  setUnauthorizedHandler(null);
});

describe("apiRequest", () => {
  it("sends credentials and the CSRF header for unsafe methods", async () => {
    document.cookie = "cronpulse_csrf=csrf%20token; path=/";
    const fetchMock = vi.fn(
      async (_input: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify({ id: "mon-1" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const result = await apiRequest<{ id: string }>("/monitors", {
      method: "POST",
      body: { name: "Nightly backup" },
    });

    expect(result).toEqual({ id: "mon-1" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const call = fetchMock.mock.calls[0];
    const url = call?.[0];
    const init = call?.[1];
    expect(url).toBe("/api/v1/monitors");
    expect(init?.credentials).toBe("include");
    expect(init?.method).toBe("POST");
    const headers = init?.headers as Record<string, string>;
    expect(headers["X-CSRF-Token"]).toBe("csrf token");
    expect(headers.Accept).toBe("application/json");
    expect(headers["Content-Type"]).toBe("application/json");
    expect(init?.body).toBe(JSON.stringify({ name: "Nightly backup" }));
  });

  it("does not attach the CSRF header to safe requests", async () => {
    document.cookie = "cronpulse_csrf=csrf-token; path=/";
    const fetchMock = vi.fn(
      async (_input: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await apiRequest("/monitors");

    const call = fetchMock.mock.calls[0];
    const init = call?.[1];
    const headers = init?.headers as Record<string, string>;
    expect(init?.method).toBe("GET");
    expect(headers["X-CSRF-Token"]).toBeUndefined();
    expect(init?.credentials).toBe("include");
  });

  it("returns undefined for 204 responses", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 204 })));
    await expect(apiRequest("/monitors/mon-1", { method: "DELETE" })).resolves.toBeUndefined();
  });

  it("parses error envelopes and notifies the unauthorized handler for protected 401s", async () => {
    const onUnauthorized = vi.fn();
    setUnauthorizedHandler(onUnauthorized);
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              error: {
                code: "unauthenticated",
                message: "Authentication required.",
                request_id: "req-123",
              },
            }),
            { status: 401, headers: { "Content-Type": "application/json" } },
          ),
      ),
    );

    const error = await apiRequest("/auth/me").catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(401);
    expect(apiError.code).toBe("unauthenticated");
    expect(apiError.message).toBe("Authentication required.");
    expect(apiError.requestId).toBe("req-123");
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  it("does not notify the unauthorized handler for failed logins", async () => {
    const onUnauthorized = vi.fn();
    setUnauthorizedHandler(onUnauthorized);
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({ error: { code: "invalid_credentials", message: "Invalid email or password." } }),
            { status: 401, headers: { "Content-Type": "application/json" } },
          ),
      ),
    );

    await expect(apiRequest("/auth/login", { method: "POST", body: {} })).rejects.toBeInstanceOf(
      ApiError,
    );
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it("does not notify the unauthorized handler for password reset requests", async () => {
    const onUnauthorized = vi.fn();
    setUnauthorizedHandler(onUnauthorized);
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({ error: { code: "rate_limited", message: "Try again later." } }),
            { status: 401, headers: { "Content-Type": "application/json" } },
          ),
      ),
    );

    await expect(
      apiRequest("/auth/forgot-password", { method: "POST", body: { email: "a@b.co" } }),
    ).rejects.toBeInstanceOf(ApiError);
    await expect(
      apiRequest("/auth/reset-password", { method: "POST", body: { token: "t", password: "p" } }),
    ).rejects.toBeInstanceOf(ApiError);
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it("maps network failures to a friendly ApiError", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("Failed to fetch");
      }),
    );

    const error = (await apiRequest("/dashboard/summary").catch((caught: unknown) => caught)) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(0);
    expect(error.code).toBe("network_error");
    expect(errorMessage(error)).toContain("Unable to reach the server");
  });

  it("summarizes validation details", () => {
    const error = new ApiError("Validation failed.", 422, "validation_error", [
      { field: "body.name", message: "Field required" },
      { field: "body.interval_seconds", message: "Input should be greater than or equal to 10" },
    ]);
    expect(errorMessage(error)).toBe(
      "Validation failed: Field required; Input should be greater than or equal to 10",
    );
  });

  it("reads the CSRF token from the configured cookie names", () => {
    expect(getCsrfToken()).toBeNull();
    document.cookie = "cronpulse_csrf=dev-token; path=/";
    expect(getCsrfToken()).toBe("dev-token");
  });
});
