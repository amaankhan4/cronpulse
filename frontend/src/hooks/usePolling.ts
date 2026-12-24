import { useEffect, useRef } from "react";

/**
 * Runs a callback on an interval only while the tab is visible. When the tab becomes
 * visible again the callback runs immediately, then resumes the interval. Overlapping
 * executions are skipped.
 */
export function usePolling(
  callback: () => void | Promise<void>,
  intervalMs: number,
  enabled = true,
): void {
  const savedCallback = useRef(callback);

  useEffect(() => {
    savedCallback.current = callback;
  }, [callback]);

  useEffect(() => {
    if (!enabled) {
      return;
    }

    let cancelled = false;
    let inFlight = false;

    const run = async () => {
      if (cancelled || inFlight || document.visibilityState === "hidden") {
        return;
      }
      inFlight = true;
      try {
        await savedCallback.current();
      } catch {
        // Polling failures are non-fatal; the next tick or manual refresh can recover.
      } finally {
        inFlight = false;
      }
    };

    const onVisibilityChange = () => {
      if (document.visibilityState === "visible") {
        void run();
      }
    };

    const timer = window.setInterval(() => {
      void run();
    }, intervalMs);
    document.addEventListener("visibilitychange", onVisibilityChange);

    return () => {
      cancelled = true;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [intervalMs, enabled]);
}
