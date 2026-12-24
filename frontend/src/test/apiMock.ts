import { vi } from "vitest";

export interface MockRequest {
  url: URL;
  method: string;
  body: unknown;
  headers: Headers;
}

export type MockHandler = (request: MockRequest) => Response | Promise<Response>;

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export function emptyResponse(status = 204): Response {
  return new Response(null, { status });
}

export function errorResponse(
  status: number,
  code: string,
  message: string,
  details: unknown = null,
): Response {
  return jsonResponse(
    { error: { code, message, details, request_id: "test-request-id" } },
    status,
  );
}

export function installFetch(handler: MockHandler) {
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const rawUrl =
      typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const url = new URL(rawUrl, "http://localhost");
    const method = (init?.method ?? "GET").toUpperCase();
    const headers = new Headers(init?.headers);
    let body: unknown = undefined;
    if (typeof init?.body === "string" && init.body.length > 0) {
      body = JSON.parse(init.body) as unknown;
    }
    return handler({ url, method, body, headers });
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}
