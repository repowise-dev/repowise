import { apiGet } from "./client";
import type { CodeSearchResponse } from "@repowise-dev/types/generated/http";
import type { SearchResultResponse } from "./types";

export type {
  CodeSearchFileHit,
  CodeSearchLineMatch,
  CodeSearchRepoStatus,
  CodeSearchResponse,
} from "@repowise-dev/types/generated/http";

export async function search(
  query: string,
  opts?: {
    search_type?: "semantic" | "fulltext";
    limit?: number;
    repo_id?: string;
  },
): Promise<SearchResultResponse[]> {
  const params: Record<string, string | number> = {
    query,
    search_type: opts?.search_type ?? "semantic",
    limit: opts?.limit ?? 10,
  };
  if (opts?.repo_id) {
    params.repo_id = opts.repo_id;
  }
  return apiGet<SearchResultResponse[]>("/api/search", params);
}

export interface CodeSearchParams {
  mode?: "content" | "path";
  regex?: boolean;
  case_sensitive?: boolean;
  whole_word?: boolean;
  path_glob?: string;
  /** Repository ids or names; omitted or empty searches every repo. */
  repos?: string[];
  limit?: number;
  max_lines_per_file?: number;
}

/** Grep-style search over the checked-out code of every indexed repo. */
export async function codeSearch(
  query: string,
  opts: CodeSearchParams = {},
): Promise<CodeSearchResponse> {
  const params: Record<string, string | number | boolean | undefined> = {
    q: query,
    mode: opts.mode ?? "content",
    regex: opts.regex || undefined,
    case_sensitive: opts.case_sensitive || undefined,
    whole_word: opts.whole_word || undefined,
    path_glob: opts.path_glob?.trim() || undefined,
    repos: opts.repos?.length ? opts.repos.join(",") : undefined,
    limit: opts.limit,
    max_lines_per_file: opts.max_lines_per_file,
  };
  return apiGet<CodeSearchResponse>("/api/code-search", params);
}
