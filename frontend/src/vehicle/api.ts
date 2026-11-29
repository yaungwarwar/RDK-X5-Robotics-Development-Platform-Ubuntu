// v0.3.0 control calls. Every write sends the fixed X-RDK-Request header the
// backend and Nginx require (CSRF guard); the session cookie is HttpOnly.
import { useCallback, useEffect, useState } from "react";

export type ControlResult<T> =
  | { ok: true; body: T }
  | { ok: false; error: string };

export async function post<T>(
  path: string,
  header: "vehicle-control" | "video-control" | "auth",
  body?: unknown,
): Promise<ControlResult<T>> {
  try {
    const response = await fetch(path, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "X-RDK-Request": header,
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = (await response.json().catch(() => null)) as
      | (T & { detail?: unknown })
      | null;
    if (!response.ok) {
      const detail = data?.detail;
      const text =
        typeof detail === "string"
          ? detail
          : Array.isArray(detail)
            ? "Invalid request"
            : `Request failed (HTTP ${response.status})`;
      return {
        ok: false,
        error: response.status === 401 ? "Log in first" : text,
      };
    }
    return { ok: true, body: data as T };
  } catch {
    return { ok: false, error: "Request failed; is the backend running?" };
  }
}

export function usePoll<T>(path: string, intervalMs: number) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const refresh = useCallback(async () => {
    try {
      const response = await fetch(path, {
        cache: "no-store",
        credentials: "same-origin",
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      setData((await response.json()) as T);
      setError(null);
    } catch {
      setError("Status unavailable");
    }
  }, [path]);
  useEffect(() => {
    void refresh();
    const timer = setInterval(() => void refresh(), intervalMs);
    return () => clearInterval(timer);
  }, [refresh, intervalMs]);
  return { data, error, refresh, setData };
}

export type AuthStatus = {
  enabled: boolean;
  configured: boolean;
  authenticated: boolean;
};
