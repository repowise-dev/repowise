"use client";

import { useEffect, useRef, useState } from "react";
import useSWR from "swr";
import { ApiClientError } from "@/lib/api/client";

/** While a briefing is being prepared, ask again this often... */
export const BRIEFING_POLL_MS = 4_000;
/** ...for at most this long per request; then the page shows what it has. */
export const BRIEFING_POLL_LIMIT_MS = 120_000;

function isNotFound(err: unknown): boolean {
  return err instanceof ApiClientError && err.status === 404;
}

/**
 * One briefing, asked for again every few seconds while `isPending` says the
 * server is still preparing it, for up to two minutes per `key`. A null `key`
 * waits. A 404 is not retried. `fallback` is an answer the page already has.
 */
export function usePolledBriefing<T>(
  key: string | null,
  load: () => Promise<T>,
  isPending: (briefing: T | undefined) => boolean,
  fallback?: T,
) {
  // When polling for this key started; a new key starts a new two minutes.
  const started = useRef<{ key: string | null; at: number }>({ key: null, at: 0 });
  if (started.current.key !== key) started.current = { key, at: Date.now() };

  const { data, error, isLoading, mutate } = useSWR<T>(key, load, {
    ...(fallback === undefined ? {} : { fallbackData: fallback }),
    revalidateOnFocus: false,
    // The app-wide 60 s dedupe would swallow every poll below a minute.
    dedupingInterval: BRIEFING_POLL_MS / 2,
    refreshInterval: (latest) =>
      isPending(latest) && Date.now() - started.current.at < BRIEFING_POLL_LIMIT_MS ? BRIEFING_POLL_MS : 0,
    shouldRetryOnError: (err) => !isNotFound(err),
  });
  // Polling stops after the limit; the page must then say so rather than keep
  // showing "writing" with nothing asking again.
  // Keyed by when polling started too: coming back to a window starts it afresh.
  const [expired, setExpired] = useState<{ key: string; at: number } | null>(null);
  const pending = isPending(data);
  useEffect(() => {
    if (!key || !pending) return;
    const at = started.current.at;
    const timer = setTimeout(() => setExpired({ key, at }), Math.max(BRIEFING_POLL_LIMIT_MS - (Date.now() - at), 0));
    return () => clearTimeout(timer);
  }, [key, pending]);
  const stalled = pending && expired?.key === key && expired.at === started.current.at;
  return { briefing: data, error, notFound: isNotFound(error), isLoading, stalled, reload: () => void mutate() };
}
