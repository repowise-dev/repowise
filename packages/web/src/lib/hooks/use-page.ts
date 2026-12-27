"use client";

import useSWR from "swr";
import { getPageById, getPageVersions } from "@/lib/api/pages";
import type { PageResponse, PageVersionResponse } from "@/lib/api/types";

/** `repoId` routes the lookup to the right store; a workspace server keeps one
 *  database per repo and the primary cannot see the others' pages. */
export function usePage(pageId: string | null, repoId?: string) {
  const { data, error, isLoading, mutate } = useSWR<PageResponse>(
    // Keyed by repo too: two repos of a workspace can hold the same page id.
    pageId ? `page:${repoId ?? ""}:${pageId}` : null,
    () => getPageById(pageId!, repoId),
    { revalidateOnFocus: false },
  );
  return { page: data, error, isLoading, mutate };
}

export function usePageVersions(pageId: string | null, repoId?: string) {
  const { data, error, isLoading } = useSWR<PageVersionResponse[]>(
    pageId ? `page:${repoId ?? ""}:${pageId}:versions` : null,
    () => getPageVersions(pageId!, repoId),
    { revalidateOnFocus: false },
  );
  return { versions: data ?? [], error, isLoading };
}
