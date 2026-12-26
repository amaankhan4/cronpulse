import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";

import { api } from "../api";
import { errorMessage } from "../api/client";
import { AuthShell } from "../components/AuthShell";
import { ErrorBanner } from "../components/Feedback";

function readTokenFromLocation(): string {
  if (typeof window === "undefined") {
    return "";
  }
  return new URLSearchParams(window.location.search).get("token")?.trim() ?? "";
}

export function ResetPasswordPage() {
  const [token] = useState(readTokenFromLocation);
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [completed, setCompleted] = useState(false);

  useEffect(() => {
    // Keep the single-use token out of the address bar, history, and referrers.
    if (typeof window !== "undefined" && window.location.search) {
      window.history.replaceState({}, "", `${window.location.pathname}${window.location.hash}`);
    }
  }, []);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    if (password.length < 12) {
      setError("Password must be at least 12 characters.");
      return;
    }
    if (password.length > 128) {
      setError("Password must be at most 128 characters.");
      return;
    }
    if (!password.trim()) {
      setError("Password must contain at least one non-whitespace character.");
      return;
    }
    if (password !== confirmPassword) {
      setError("Passwords do not match.");
      return;
    }
    setSubmitting(true);
    try {
      await api.resetPassword(token, password);
      setCompleted(true);
      setPassword("");
      setConfirmPassword("");
    } catch (caught) {
      setError(errorMessage(caught));
    } finally {
      setSubmitting(false);
    }
  }

  if (!token) {
    return (
      <AuthShell
        title="Reset password"
        subtitle="Choose a new password for your CronPulse account."
        footer={
          <>
            Need a new link? <Link to="/forgot-password">Request a password reset</Link>
          </>
        }
      >
        <div className="form-stack">
          <ErrorBanner message="This password reset link is missing or invalid." />
          <Link className="btn btn-secondary btn-block" to="/login">
            Back to sign in
          </Link>
        </div>
      </AuthShell>
    );
  }

  if (completed) {
    return (
      <AuthShell
        title="Password updated"
        subtitle="Choose a new password for your CronPulse account."
        footer={
          <>
            Back to <Link to="/login">Sign in</Link>
          </>
        }
      >
        <div className="form-stack">
          <div className="alert alert-success" role="status">
            <span className="alert-text">
              Your password has been reset. All other sessions have been signed out.
            </span>
          </div>
          <Link className="btn btn-primary btn-block" to="/login">
            Sign in with your new password
          </Link>
        </div>
      </AuthShell>
    );
  }

  return (
    <AuthShell
      title="Choose a new password"
      subtitle="This link can be used once. Resetting your password signs out all other sessions."
      footer={
        <>
          Need a new link? <Link to="/forgot-password">Request a password reset</Link>
        </>
      }
    >
      <form className="form-stack" onSubmit={(event) => void handleSubmit(event)}>
        {error ? <ErrorBanner message={error} /> : null}
        <div className="field">
          <label className="field-label" htmlFor="reset-password">
            New password
          </label>
          <input
            id="reset-password"
            name="password"
            type="password"
            autoComplete="new-password"
            minLength={12}
            maxLength={128}
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            aria-describedby="reset-password-hint"
          />
          <p className="field-hint" id="reset-password-hint">
            At least 12 characters. Use a unique passphrase you do not reuse elsewhere.
          </p>
        </div>
        <div className="field">
          <label className="field-label" htmlFor="reset-confirm-password">
            Confirm new password
          </label>
          <input
            id="reset-confirm-password"
            name="confirm-password"
            type="password"
            autoComplete="new-password"
            required
            value={confirmPassword}
            onChange={(event) => setConfirmPassword(event.target.value)}
          />
        </div>
        <button type="submit" className="btn btn-primary btn-block" disabled={submitting}>
          {submitting ? "Resetting password…" : "Reset password"}
        </button>
      </form>
    </AuthShell>
  );
}
