"use client";

import { useEffect, useState } from "react";

import { apiGet } from "@/lib/api";
import type { HealthResponse } from "@/types/api";

type State =
  | { kind: "loading" }
  | { kind: "ok"; status: string }
  | { kind: "error"; message: string };

export function BackendStatus() {
  const [state, setState] = useState<State>({ kind: "loading" });
  // Incrementing this re-runs the effect below (used by the Retry button).
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    apiGet<HealthResponse>("/health", controller.signal).then(
      (health) => setState({ kind: "ok", status: health.status }),
      (error: unknown) => {
        if (controller.signal.aborted) return;
        setState({
          kind: "error",
          message: error instanceof Error ? error.message : "Unknown error",
        });
      },
    );
    return () => controller.abort();
  }, [attempt]);

  function retry() {
    setState({ kind: "loading" });
    setAttempt((n) => n + 1);
  }

  return (
    <section aria-live="polite" className="status-card">
      <h2>Backend status</h2>
      {state.kind === "loading" && <p>Checking…</p>}
      {state.kind === "ok" && (
        <p>
          <span className="badge badge-ok">Connected</span> Backend reports “{state.status}”.
        </p>
      )}
      {state.kind === "error" && (
        <>
          <p>
            <span className="badge badge-error">Unavailable</span> {state.message}
          </p>
          <button type="button" onClick={retry}>
            Retry
          </button>
        </>
      )}
    </section>
  );
}
