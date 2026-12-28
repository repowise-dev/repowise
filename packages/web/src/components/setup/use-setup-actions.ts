"use client";

import useSWR from "swr";
import type { ActionRule, ActionsResponse, NextAction } from "@repowise-dev/types/actions";
import type { NextAction as SetupAction } from "@repowise-dev/types/generated/http";
import { getActionPrompt, getActions } from "@/lib/api/actions";
import { useEvidenceConnected, useSetupData } from "./use-setup";

/** The same key the overview's Do next seeds, so one read serves both. */
export const actionsKey = (repoId: string) => `actions:${repoId}`;

/** The repo's next actions, setup steps included. Read once per page; a null
 *  repo reads nothing. */
export function useRepoActions(repoId: string | null) {
  return useSWR<ActionsResponse>(repoId ? actionsKey(repoId) : null, () => getActions(repoId!), {
    revalidateOnFocus: false,
    shouldRetryOnError: false,
  });
}

/** The visible action a rule raised, in either horizon; null when it raised none. */
export function findAction(
  view: Pick<ActionsResponse, "horizons"> | null | undefined,
  rule: ActionRule,
): NextAction | null {
  for (const horizon of Object.values(view?.horizons ?? {})) {
    const hit = horizon.actions.find((a) => a.rule === rule);
    if (hit) return hit;
  }
  return null;
}

/**
 * The error tracker a `plugin_suggested` step asks to connect (its row lands
 * on Production's errors surface), by the catalog's name for it; null when
 * no step asks for one. Read from the Setup payload's rows, which are
 * uncapped, by the row's plugin id, never its title.
 */
export function errorsTrackerOf(
  rows: readonly SetupAction[] | undefined,
  plugins: Record<string, { title: string }> | null | undefined,
): string | null {
  const plugin = rows?.find(
    (a) => a.rule === "plugin_suggested" && a.surface === "performance" && a.plugin,
  )?.plugin;
  if (!plugin) return null;
  return plugins?.[plugin]?.title ?? plugin;
}

/**
 * Whether runtime evidence is stored for the repo, the profile or benchmark
 * files the `evidence_found` step names, and the error tracker a plugin step
 * asks to connect when the code reports to one and no error run is stored.
 * The steps come from the Setup payload. Null until both reads settle, or
 * when the evidence status cannot be read, so a view stays silent instead of
 * guessing.
 */
export function useRuntimeEvidence(
  repoId: string,
): { connected: boolean; found: string[]; errorsTracker: string | null } | null {
  const connected = useEvidenceConnected(repoId);
  const { data, error } = useSetupData(repoId);
  if (connected === null) return null;
  if (!data && !error) return null;
  const rows = data?.setup?.actions;
  const step = rows?.find((a) => a.rule === "evidence_found");
  return {
    connected,
    found: step?.details?.map((d) => d.path) ?? [],
    errorsTracker: errorsTrackerOf(rows, data?.setup?.plugins),
  };
}

/**
 * A model source found on this machine that could write the docs (the
 * `docs_model_ready` step: a key or a local model), and that step's prompt,
 * read from the server so it is the same text `repowise next` prints. Null
 * while there is none, so a surface shows its plain keyless state.
 */
export function useModelReady(repoId: string | null): { source: string; prompt: string | null } | null {
  const { data } = useRepoActions(repoId);
  const step = repoId ? findAction(data, "docs_model_ready") : null;
  const { data: prompt } = useSWR(
    step ? ["action-prompt", repoId, step.id] : null,
    async () => (await getActionPrompt(repoId!, step!.id)).text,
    { revalidateOnFocus: false, shouldRetryOnError: false },
  );
  const source = step?.why.find((w) => w.label === "model found")?.value;
  return source ? { source, prompt: prompt ?? null } : null;
}
