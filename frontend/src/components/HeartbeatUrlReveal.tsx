import { useEffect, useId, useState } from "react";

type CopyState = "idle" | "copied" | "failed";

export function HeartbeatUrlReveal({
  url,
  onDismiss,
}: {
  url: string;
  onDismiss?: () => void;
}) {
  const [copyState, setCopyState] = useState<CopyState>("idle");
  const inputId = useId();
  const warningId = useId();

  useEffect(() => {
    setCopyState("idle");
  }, [url]);

  async function handleCopy() {
    try {
      if (!navigator.clipboard?.writeText) {
        throw new Error("Clipboard is unavailable");
      }
      await navigator.clipboard.writeText(url);
      setCopyState("copied");
    } catch {
      setCopyState("failed");
    }
  }

  return (
    <div className="secret-panel">
      <div className="alert alert-warning" id={warningId}>
        <strong>Shown only once.</strong> Copy this heartbeat URL now and store it in your
        secrets manager. Leaving or refreshing this page hides it permanently; CronPulse stores
        only a hash, so a lost URL must be rotated.
      </div>
      <label className="field-label" htmlFor={inputId}>
        Heartbeat URL
      </label>
      <div className="secret-row">
        <input
          id={inputId}
          className="secret-url"
          type="text"
          readOnly
          value={url}
          spellCheck={false}
          autoComplete="off"
          aria-describedby={warningId}
          onFocus={(event) => event.currentTarget.select()}
        />
        <button type="button" className="btn btn-primary" onClick={() => void handleCopy()}>
          {copyState === "copied" ? "Copied!" : "Copy URL"}
        </button>
      </div>
      {copyState === "copied" ? (
        <p className="field-success" role="status">
          Heartbeat URL copied to the clipboard.
        </p>
      ) : null}
      {copyState === "failed" ? (
        <p className="field-error" role="alert">
          Clipboard access failed. Select the URL above and copy it manually.
        </p>
      ) : null}
      <p className="field-hint">
        Append a signal to the base URL from your job: <code>/start</code>,{" "}
        <code>/success</code>, or <code>/fail</code>.
      </p>
      <pre className="code-hint">
        <code>{`curl -fsS -X POST "${url}/success"`}</code>
      </pre>
      <p className="field-hint">
        Anyone with this URL can send heartbeats for this monitor. Never commit it to source
        control or paste it into logs, tickets, or chat.
      </p>
      {onDismiss ? (
        <div className="form-actions">
          <button type="button" className="btn btn-secondary" onClick={onDismiss}>
            I&apos;ve saved it — hide URL
          </button>
        </div>
      ) : null}
    </div>
  );
}
