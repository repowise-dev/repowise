// @vitest-environment jsdom

import { describe, expect, it, vi } from "vitest";
import { renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { SWRConfig } from "swr";
import type { HistoryFilters } from "@repowise-dev/types/history";
import { useCommitPages } from "./use-commit-pages";

vi.mock("@/lib/api/git", () => ({ getCommitsPage: vi.fn(async () => ({ items: [], total: 0, has_more: false, next_offset: null })) }));

const page = (shas: string[]) =>
  ({ items: shas.map((sha) => ({ sha })), total: shas.length, has_more: false, next_offset: null }) as never;

const wrapper = ({ children }: { children: ReactNode }) => (
  <SWRConfig value={{ provider: () => new Map() }}>{children}</SWRConfig>
);

describe("useCommitPages", () => {
  it("shows the server's first page for new filters, not the last filters' rows", () => {
    // "Show all time" over an empty month re-rendered the server with every
    // commit, and the list kept the empty month.
    const query = { sort: "date", kind: "all" } as const;
    const { result, rerender } = renderHook(
      ({ filters, initial }) => useCommitPages("r1", filters, query, initial),
      { wrapper, initialProps: { filters: { since: "2026-11-18T00:00:00.000Z" } as HistoryFilters, initial: page([]) } },
    );
    expect(result.current.commits).toHaveLength(0);
    rerender({ filters: {}, initial: page(["a", "b", "c"]) });
    expect(result.current.commits.map((c) => c.sha)).toEqual(["a", "b", "c"]);
    expect(result.current.total).toBe(3);
  });
});
