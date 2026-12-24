"use client";

import { useCallback, useEffect, useRef } from "react";
import { useRouter, useSearchParams } from "next/navigation";

/**
 * The page's URL params, and an edit that rewrites them: in place, or with a
 * history entry when the edit opens another view and Back should return. Two edits in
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
  const editParams = useCallback(
    (edit: (p: URLSearchParams) => void, history: "replace" | "push" = "replace") => {
      const params = new URLSearchParams(pendingQuery.current ?? searchParams.toString());
      edit(params);
      const query = params.toString();
      pendingQuery.current = query;
      // `replace` by default: exploring a diagram should not fill the back button.
      router[history](query ? `?${query}` : path, { scroll: false });
    },
    [router, searchParams, path],
  );
  return { searchParams, editParams };
}
