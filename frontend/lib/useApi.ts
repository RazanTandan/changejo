"use client";

// Minimal client-side data loading for one API path: loading/error states,
// manual reload, optional polling, and stale-response protection.

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";

import { ApiError, apiGet, errorMessage } from "@/lib/api";

export interface ApiData<T> {
  data: T | undefined;
  error: string | undefined;
  /** The last request failed with HTTP 404 (the item does not exist). */
  notFound: boolean;
  /** True only until the first response (later refreshes keep showing data). */
  loading: boolean;
  reload: () => void;
}

export function useApi<T>(path: string | null, options: { pollMs?: number } = {}): ApiData<T> {
  const { pollMs } = options;
  const [data, setData] = useState<T>();
  const [error, setError] = useState<string>();
  const [notFound, setNotFound] = useState(false);
  const [settledPath, setSettledPath] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const latest = useRef(0);

  useEffect(() => {
    if (path === null) return;
    const controller = new AbortController();
    const requestId = ++latest.current;
    apiGet<T>(path, controller.signal).then(
      (value) => {
        if (requestId !== latest.current) return; // a newer request superseded this one
        setData(value);
        setError(undefined);
        setNotFound(false);
        setSettledPath(path);
      },
      (reason: unknown) => {
        if (controller.signal.aborted || requestId !== latest.current) return;
        setError(errorMessage(reason));
        setNotFound(reason instanceof ApiError && reason.status === 404);
        setSettledPath(path);
      },
    );
    return () => controller.abort();
  }, [path, version]);

  useEffect(() => {
    if (!pollMs || path === null) return;
    const timer = setInterval(() => {
      // Don't poll a hidden tab; refresh as soon as it is visible again.
      if (document.visibilityState === "visible") setVersion((v) => v + 1);
    }, pollMs);
    const onVisible = () => {
      if (document.visibilityState === "visible") setVersion((v) => v + 1);
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [path, pollMs]);

  const reload = useCallback(() => setVersion((v) => v + 1), []);
  const current = settledPath === path;
  return {
    data: current ? data : undefined,
    error: current ? error : undefined,
    notFound: current && notFound,
    loading: path !== null && !current,
    reload,
  };
}

// One shared clock for "5 min ago" labels, ticking every 30 s while anything
// uses it. During server prerendering it reads 0 (nothing time-relative is
// rendered before data has loaded in the browser).
const TICK_MS = 30_000;
let clockValue = 0;
let clockTimer: ReturnType<typeof setInterval> | undefined;
const clockListeners = new Set<() => void>();

function subscribeClock(listener: () => void): () => void {
  clockListeners.add(listener);
  if (clockTimer === undefined) {
    // Restarting after an idle period: don't show a stale time.
    clockValue = Date.now();
    clockTimer = setInterval(() => {
      clockValue = Date.now();
      clockListeners.forEach((notify) => notify());
    }, TICK_MS);
  }
  return () => {
    clockListeners.delete(listener);
    if (clockListeners.size === 0 && clockTimer !== undefined) {
      clearInterval(clockTimer);
      clockTimer = undefined;
    }
  };
}

function clockSnapshot(): number {
  if (clockValue === 0) clockValue = Date.now();
  return clockValue;
}

/** Current time in ms, updated every 30 s. */
export function useNow(): number {
  return useSyncExternalStore(subscribeClock, clockSnapshot, () => 0);
}
