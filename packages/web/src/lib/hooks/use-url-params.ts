"use client";

import { useCallback, useEffect, useRef } from "react";
import { useRouter, useSearchParams } from "next/navigation";

/**
 * The page's URL params, and an edit that rewrites them in place. Two edits in
 * one tick build on each other: the second reads the query the first wrote,
 * not the one still rendered, so neither is lost.
 */
export function useUrlParams(path: string) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const pendingQuery = useRef<string | null>(null);
  useEffect(() => {
    pendingQuery.current = null;
  }, [searchParams]);
  const replaceParams = useCallback(
    (edit: (p: URLSearchParams) => void) => {
      const params = new URLSearchParams(pendingQuery.current ?? searchParams.toString());
      edit(params);
      const query = params.toString();
      pendingQuery.current = query;
      // `replace`, not `push`: exploring a diagram should not fill the back button.
      router.replace(query ? `?${query}` : path, { scroll: false });
    },
    [router, searchParams, path],
  );
  return { searchParams, replaceParams };
}
