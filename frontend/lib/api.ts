"use client";
import { useCallback, useEffect, useState } from "react";
import type { ApiErrorBody, DataFreshness, Envelope } from "./types";

export class ApiError extends Error {
  constructor(public status: number, message: string, public freshness?: DataFreshness) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<Envelope<T>> {
  let res: Response;
  try {
    res = await fetch(`/api${path}`, { cache: "no-store", ...init });
  } catch {
    throw new ApiError(0, "Cannot reach the TokenLedger API");
  }
  const body = (await res.json().catch(() => null)) as Envelope<T> | ApiErrorBody | null;
  if (!res.ok || !body || "error" in body) {
    const err = body && "error" in body ? body : null;
    throw new ApiError(res.status, err?.error.message ?? (body ? `HTTP ${res.status}` : `HTTP ${res.status}: the API is down or sent an unreadable response`), err?.data_freshness);
  }
  return body;
}

export const getJson = <T,>(path: string) => request<T>(path);
export const postJson = <T,>(path: string) => request<T>(path, { method: "POST" });

export interface ApiState<T> {
  data: T | null;
  freshness: DataFreshness | null;
  error: ApiError | null;
  loading: boolean;
  reload: () => void;
}

/** Fetch `path` (null = skip). Keeps the previous data on screen while a refetch is in flight. */
export function useApi<T>(path: string | null, pollMs?: number): ApiState<T> {
  const [data, setData] = useState<T | null>(null);
  const [freshness, setFreshness] = useState<DataFreshness | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(path !== null);
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    if (path === null) return;
    let cancelled = false;
    setLoading(true);
    getJson<T>(path)
      .then((r) => {
        if (cancelled) return;
        setData(r.data);
        setFreshness(r.data_freshness);
        setError(null);
      })
      .catch((e: ApiError) => {
        if (cancelled) return;
        setError(e);
        if (e.freshness) setFreshness(e.freshness);
      })
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [path, tick]);

  useEffect(() => {
    if (!pollMs) return;
    const id = setInterval(reload, pollMs);
    return () => clearInterval(id);
  }, [pollMs, reload]);

  return { data, freshness, error, loading, reload };
}
