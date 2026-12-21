"use client";

import { Check } from "lucide-react";
import { useTranslations } from "next-intl";
import { cn } from "@/lib/utils/cn";
import type { RepoResponse } from "@/lib/api/types";
import { setupHref } from "@/components/settings/settings-groups";
import { ladderFacts, ladderProgress } from "./setup-rows";
import { useSetupData } from "./use-setup";

/** The workspace Setup page, where the entry goes with no indexed repo active. */
export const WORKSPACE_SETUP_HREF = "/settings/setup";

/**
 * The repo whose progress the Setup entry shows: the active one, once it has
 * an index. A repo still waiting for its first index has its own call to action.
 */
export function setupEntryRepoId(
  repos: RepoResponse[],
  activeRepoId: string | undefined,
): string | undefined {
  const repo = repos.find((r) => r.id === activeRepoId);
  if (!repo || repo.id.startsWith("ws:")) return undefined;
  if (repo.workspace_status === "needs_index" || repo.workspace_status === "missing_dir") {
    return undefined;
  }
  return repo.id;
}

/**
 * Where setup stands for one repo: the served ladder's rungs done of its
 * rungs, the one count the Setup page, Overview and the workspace show too.
 * A quiet done state once every rung is done.
 */
export type SetupProgress = { state: "ladder"; done: number; total: number } | { state: "done" };

/** Null with no repo, and until the repo's setup is read. */
export function useSetupProgress(repoId: string | undefined): SetupProgress | null {
  // The server caches this payload (a minute fresh, five stale), so a page
  // load asking for it does not rerun doctor.
  const { data } = useSetupData(repoId ?? null);
  const facts = data ? ladderFacts(data) : null;
  if (!facts) return null;
  const { done, total } = ladderProgress(facts);
  return done === total ? { state: "done" } : { state: "ladder", done, total };
}

/** Workspace setup: every member's place on the ladder, in one table. */
export const WORKSPACE_MEMBERS_SETUP_HREF = "/workspace/setup";

/**
 * The one Setup entry for the sidebar and mobile nav: where it links, what it
 * is called, and its progress. It names its scope, because the "3/5" beside
 * it is one repository's ladder: Repository setup with a repository active,
 * Workspace setup in a workspace with none, plain Setup otherwise.
 */
export function useSetupEntry(
  repos: RepoResponse[],
  activeRepoId: string | undefined,
  isWorkspace = false,
) {
  const repoId = setupEntryRepoId(repos, activeRepoId);
  const progress = useSetupProgress(repoId);
  if (repoId) return { href: setupHref(repoId), labelKey: "repoSetup", progress };
  if (isWorkspace) {
    return { href: WORKSPACE_MEMBERS_SETUP_HREF, labelKey: "workspaceSetup", progress };
  }
  return { href: WORKSPACE_SETUP_HREF, labelKey: "setup", progress };
}

/** What a screen reader hears after "Setup", and the tooltip; empty while unknown. */
export function useSetupProgressText(progress: SetupProgress | null): string {
  const t = useTranslations("setup.pill");
  if (!progress) return "";
  if (progress.state === "ladder") return t("ladder", { done: progress.done, total: progress.total });
  return t("done");
}

/** The ring: an ink arc over a hairline track, `done / total` of the way round. */
export function SetupRing({
  done,
  total,
  className = "h-3.5 w-3.5",
}: {
  done: number;
  total: number;
  className?: string;
}) {
  const r = 5.5;
  const c = 2 * Math.PI * r;
  const share = total > 0 ? Math.min(done / total, 1) : 0;
  return (
    <svg viewBox="0 0 14 14" aria-hidden className={cn("shrink-0 -rotate-90", className)}>
      <circle cx="7" cy="7" r={r} fill="none" strokeWidth="2" className="stroke-[var(--color-border-hover)]" />
      {share > 0 && (
        <circle
          cx="7"
          cy="7"
          r={r}
          fill="none"
          strokeWidth="2"
          strokeLinecap="round"
          strokeDasharray={`${share * c} ${c}`}
          className="stroke-[var(--color-text-secondary)]"
        />
      )}
    </svg>
  );
}

/** A count beside a nav label, set like a tab's count: mono figure, no ground. */
const NAV_COUNT = "font-mono text-[11px] tabular-nums text-[var(--color-text-tertiary)]";

/**
 * What trails the expanded Setup row: "2/5" and the ring while a rung is
 * open, a quiet check after. The words ride in the tooltip and the
 * screen-reader text. Progress, not an alert: no colour, no motion.
 */
export function SetupProgressMark({ progress }: { progress: SetupProgress | null }) {
  const text = useSetupProgressText(progress);
  if (!progress) return null;
  return (
    <span className="ml-auto inline-flex shrink-0 items-center gap-1.5" title={text}>
      {progress.state === "ladder" ? (
        <>
          <span className={NAV_COUNT} aria-hidden>
            {progress.done}/{progress.total}
          </span>
          <SetupRing done={progress.done} total={progress.total} />
        </>
      ) : (
        <Check className="h-3.5 w-3.5 text-[var(--color-text-tertiary)]" aria-hidden />
      )}
      <span className="sr-only">, {text}</span>
    </span>
  );
}

/** Collapsed: a small ring on the icon while a rung is open; nothing otherwise. */
export function SetupRingBadge({ progress }: { progress: SetupProgress | null }) {
  if (progress?.state !== "ladder") return null;
  return (
    <SetupRing
      done={progress.done}
      total={progress.total}
      className="absolute bottom-1 right-1 h-2.5 w-2.5 rounded-full bg-[var(--color-bg-surface)]"
    />
  );
}
