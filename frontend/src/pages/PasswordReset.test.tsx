import { render, screen, waitFor } from "@testing-library/react";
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

const GENERIC_MESSAGE =
  "If an account exists for that email, password reset instructions have been sent.";
const RESET_TOKEN = "cp_pw_abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG";
const NEW_PASSWORD = "a brand new correct horse battery staple";

function unauthenticated(request: MockRequest): Response | null {
  if (request.method === "GET" && request.url.pathname === "/api/v1/auth/me") {
    return errorResponse(401, "unauthenticated", "Authentication required.");
  }
  return null;
}

describe("Password reset flows", () => {
  it("links from sign in to forgot password and sends a reset request", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/login");
    const requests: MockRequest[] = [];

    installFetch((request) => {
      requests.push(request);
      const auth = unauthenticated(request);
      if (auth) {
        return auth;
      }
      if (request.method === "POST" && request.url.pathname === "/api/v1/auth/forgot-password") {
        return jsonResponse({ message: GENERIC_MESSAGE }, 202);
      }
      return errorResponse(500, "unexpected", `Unexpected ${request.method} ${request.url.pathname}`);
    });

    render(<App />);
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();

    await user.click(screen.getByRole("link", { name: "Forgot password?" }));
    expect(
      await screen.findByRole("heading", { name: "Forgot your password?" }),
    ).toBeInTheDocument();

    await user.type(screen.getByLabelText("Email"), "owner@example.com");
    await user.click(screen.getByRole("button", { name: "Send reset link" }));

    expect(await screen.findByRole("status")).toHaveTextContent(GENERIC_MESSAGE);
    const forgotRequest = requests.find(
      (request) =>
        request.method === "POST" && request.url.pathname === "/api/v1/auth/forgot-password",
    );
    expect(forgotRequest?.body).toEqual({ email: "owner@example.com" });
    expect(screen.getByRole("link", { name: "Back to sign in" })).toHaveAttribute(
      "href",
      "/login",
    );
  });

  it("shows a rate limit error on the forgot password form", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/forgot-password");

    installFetch((request) => {
      const auth = unauthenticated(request);
      if (auth) {
        return auth;
      }
      if (request.method === "POST" && request.url.pathname === "/api/v1/auth/forgot-password") {
        return errorResponse(
          429,
          "rate_limited",
          "Too many password reset requests. Try again later.",
          { retry_after_seconds: 900 },
        );
      }
      return errorResponse(500, "unexpected", `Unexpected ${request.method} ${request.url.pathname}`);
    });

    render(<App />);
    expect(
      await screen.findByRole("heading", { name: "Forgot your password?" }),
    ).toBeInTheDocument();

    await user.type(screen.getByLabelText("Email"), "owner@example.com");
    await user.click(screen.getByRole("button", { name: "Send reset link" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Too many password reset requests. Try again later.",
    );
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("reads the reset token once, strips it from the URL, and resets the password", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", `/reset-password?token=${RESET_TOKEN}`);
    const requests: MockRequest[] = [];

    installFetch((request) => {
      requests.push(request);
      const auth = unauthenticated(request);
      if (auth) {
        return auth;
      }
      if (request.method === "POST" && request.url.pathname === "/api/v1/auth/reset-password") {
        return emptyResponse(204);
      }
      return errorResponse(500, "unexpected", `Unexpected ${request.method} ${request.url.pathname}`);
    });

    render(<App />);
    expect(
      await screen.findByRole("heading", { name: "Choose a new password" }),
    ).toBeInTheDocument();
    await waitFor(() => expect(window.location.search).toBe(""));
    expect(window.location.pathname).toBe("/reset-password");
    expect(document.body.textContent ?? "").not.toContain(RESET_TOKEN);

    await user.type(screen.getByLabelText("New password"), NEW_PASSWORD);
    await user.type(screen.getByLabelText("Confirm new password"), "different password");
    await user.click(screen.getByRole("button", { name: "Reset password" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Passwords do not match.");
    expect(
      requests.some((request) => request.url.pathname === "/api/v1/auth/reset-password"),
    ).toBe(false);

    await user.clear(screen.getByLabelText("Confirm new password"));
    await user.type(screen.getByLabelText("Confirm new password"), NEW_PASSWORD);
    await user.click(screen.getByRole("button", { name: "Reset password" }));

    expect(await screen.findByRole("heading", { name: "Password updated" })).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Your password has been reset. All other sessions have been signed out.",
    );
    const resetRequest = requests.find(
      (request) =>
        request.method === "POST" && request.url.pathname === "/api/v1/auth/reset-password",
    );
    expect(resetRequest?.body).toEqual({ token: RESET_TOKEN, password: NEW_PASSWORD });
    expect(screen.getByRole("link", { name: "Sign in with your new password" })).toHaveAttribute(
      "href",
      "/login",
    );
  });

  it("shows an invalid or expired token error and offers a fresh link", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", `/reset-password?token=${RESET_TOKEN}`);

    installFetch((request) => {
      const auth = unauthenticated(request);
      if (auth) {
        return auth;
      }
      if (request.method === "POST" && request.url.pathname === "/api/v1/auth/reset-password") {
        return errorResponse(
          400,
          "invalid_reset_token",
          "This password reset link is invalid or has expired.",
        );
      }
      return errorResponse(500, "unexpected", `Unexpected ${request.method} ${request.url.pathname}`);
    });

    render(<App />);
    expect(
      await screen.findByRole("heading", { name: "Choose a new password" }),
    ).toBeInTheDocument();

    await user.type(screen.getByLabelText("New password"), NEW_PASSWORD);
    await user.type(screen.getByLabelText("Confirm new password"), NEW_PASSWORD);
    await user.click(screen.getByRole("button", { name: "Reset password" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This password reset link is invalid or has expired.",
    );
    expect(screen.getByRole("link", { name: "Request a password reset" })).toHaveAttribute(
      "href",
      "/forgot-password",
    );
  });

  it("handles a missing reset token without showing the form", async () => {
    window.history.replaceState({}, "", "/reset-password");

    installFetch((request) => {
      const auth = unauthenticated(request);
      if (auth) {
        return auth;
      }
      return errorResponse(500, "unexpected", `Unexpected ${request.method} ${request.url.pathname}`);
    });

    render(<App />);
    expect(await screen.findByRole("heading", { name: "Reset password" })).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(
      "This password reset link is missing or invalid.",
    );
    expect(screen.queryByLabelText("New password")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Request a password reset" })).toHaveAttribute(
      "href",
      "/forgot-password",
    );
  });
});
