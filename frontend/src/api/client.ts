const API_BASE = "/api/v1";
const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);
const UNAUTHORIZED_EXEMPT_PATHS = [
  "/auth/login",
  "/auth/register",
  "/auth/forgot-password",
  "/auth/reset-password",
];

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: unknown;
  readonly requestId: string | null;

  constructor(
    message: string,
    status: number,
    code: string,
    details: unknown = null,
    requestId: string | null = null,
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
    this.requestId = requestId;
  }
}

let unauthorizedHandler: (() => void) | null = null;

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function readCookie(name: string): string | null {
  if (typeof document === "undefined") {
    return null;
  }
  const prefix = `${name}=`;
  for (const part of document.cookie.split(";")) {
    const trimmed = part.trim();
    if (trimmed.startsWith(prefix)) {
      try {
        return decodeURIComponent(trimmed.slice(prefix.length));
      } catch {
        return trimmed.slice(prefix.length);
      }
    }
  }
  return null;
}

export function getCsrfToken(): string | null {
  return readCookie("cronpulse_csrf") ?? readCookie("__Host-cronpulse_csrf");
}

export interface RequestOptions {
  method?: "GET" | "POST" | "PATCH" | "DELETE";
  body?: unknown;
  signal?: AbortSignal;
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const method = options.method ?? "GET";
  const headers: Record<string, string> = { Accept: "application/json" };
  let body: string | undefined;

  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.body);
  }
  if (!SAFE_METHODS.has(method)) {
    const csrfToken = getCsrfToken();
    if (csrfToken) {
      headers["X-CSRF-Token"] = csrfToken;
    }
  }

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      method,
      headers,
      credentials: "include",
      body,
      signal: options.signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw error;
    }
    throw new ApiError(
      "Unable to reach the server. Check your connection and try again.",
      0,
      "network_error",
    );
  }

  const text = await response.text();
  let payload: unknown;
  if (text) {
    try {
      payload = JSON.parse(text) as unknown;
    } catch {
      payload = undefined;
    }
  }

  if (!response.ok) {
    const envelope = isRecord(payload) && isRecord(payload.error) ? payload.error : null;
    const message =
      typeof envelope?.message === "string" && envelope.message
        ? envelope.message
        : `Request failed with status ${response.status}.`;
    const code =
      typeof envelope?.code === "string" && envelope.code ? envelope.code : "request_failed";
    const requestId =
      typeof envelope?.request_id === "string" ? envelope.request_id : null;
    const apiError = new ApiError(message, response.status, code, envelope?.details ?? null, requestId);
    if (
      response.status === 401 &&
      !UNAUTHORIZED_EXEMPT_PATHS.some((exempt) => path.startsWith(exempt)) &&
      unauthorizedHandler
    ) {
      unauthorizedHandler();
    }
    throw apiError;
  }

  if (response.status === 204) {
    return undefined as T;
  }
  if (payload === undefined) {
    throw new ApiError(
      "Received an invalid response from the server.",
      response.status,
      "invalid_response",
    );
  }
  return payload as T;
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 422 && Array.isArray(error.details)) {
      const messages = error.details
        .map((detail) =>
          isRecord(detail) && typeof detail.message === "string" ? detail.message : null,
        )
        .filter((message): message is string => Boolean(message));
      if (messages.length > 0) {
        return `Validation failed: ${messages.join("; ")}`;
      }
    }
    return error.message;
  }
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return "Something went wrong. Please try again.";
}

export function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}
