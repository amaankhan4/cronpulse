import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";

import { api } from "../api";
import { errorMessage } from "../api/client";
import { AuthShell } from "../components/AuthShell";
import { ErrorBanner } from "../components/Feedback";

const FALLBACK_MESSAGE =
  "If an account exists for that email, password reset instructions have been sent.";

export function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sentMessage, setSentMessage] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    if (!email.trim()) {
      setError("Enter your email address.");
      return;
    }
    setSubmitting(true);
    try {
      const response = await api.forgotPassword(email.trim());
      setSentMessage(response.message || FALLBACK_MESSAGE);
    } catch (caught) {
      setError(errorMessage(caught));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthShell
      title="Forgot your password?"
      subtitle="Enter your account email and we will send you a link to choose a new password."
      footer={
        <>
          Remembered your password? <Link to="/login">Sign in</Link>
        </>
      }
    >
      {sentMessage ? (
        <div className="form-stack">
          <div className="alert alert-success" role="status">
            <span className="alert-text">{sentMessage}</span>
          </div>
          <p className="muted">
            The link expires shortly and can be used once. Check your spam folder if it does not
            arrive.
          </p>
          <Link className="btn btn-secondary btn-block" to="/login">
            Back to sign in
          </Link>
        </div>
      ) : (
        <form className="form-stack" onSubmit={(event) => void handleSubmit(event)}>
          {error ? <ErrorBanner message={error} /> : null}
          <div className="field">
            <label className="field-label" htmlFor="forgot-email">
              Email
            </label>
            <input
              id="forgot-email"
              name="email"
              type="email"
              autoComplete="email"
              required
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
          </div>
          <button type="submit" className="btn btn-primary btn-block" disabled={submitting}>
            {submitting ? "Sending reset link…" : "Send reset link"}
          </button>
        </form>
      )}
    </AuthShell>
  );
}
