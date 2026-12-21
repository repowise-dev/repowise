"use client";

import { useCallback, useState, type ElementType } from "react";
import type {
  ActionHorizonKey,
  NextAction,
  WorkspaceActionsResponse,
  WorkspaceRepoActions,
} from "@repowise-dev/types/actions";

import type { AiPromptFlavor } from "../health/ai-prompt-builder";
import { ActionDrawer } from "../overview/action-drawer";
import { ActionRow, renderActionTitle, useActionPrompt } from "../overview/next-actions";
import { OverviewSection } from "../overview/section";
import { Segmented } from "../shared/segmented";
import { formatNumber } from "../lib/format";

export interface WorkspaceNextActionsProps {
  data: WorkspaceActionsResponse;
  /** Where one repository's action points, given that repository's id. */
  hrefFor: (repoId: string, action: NextAction) => string | null;
  /**
   * Where one repository's full list lives, opened on the time frame shown
   * here. The local app points it at the Overview's "Do next", expanded.
   */
  repoHref: (repoId: string, horizon: ActionHorizonKey) => string;
  /** A file's page in a given repository. */
  fileHref?: ((repoId: string, path: string) => string | null) | undefined;
  /** Where cross-repository contract changes are listed. */
  contractsHref: string;
  /** An action's agent prompt as core renders it, given its repository's id. Omit to hide the prompt. */
  loadPrompt?:
    | ((repoId: string, action: NextAction, flavor: AiPromptFlavor) => Promise<string>)
    | undefined;
  LinkComponent?: ElementType | undefined;
  /** The list's own words. English by default; the actions' text is the server's. */
  copy?: Partial<WorkspaceNextActionsCopy> | undefined;
}

export interface WorkspaceNextActionsCopy {
  title: string;
  timeFrame: string;
  week: string;
  weekHint: string;
  quarter: string;
  quarterHint: string;
  /** Work found: `places` counts the repositories with work, plus one for cross-repo work. */
  statusWork: (total: number, places: number, horizon: ActionHorizonKey) => string;
  /** Nothing found, and every repository was checked. */
  statusClear: (checked: number, horizon: ActionHorizonKey) => string;
  /** Nothing found in the repositories checked, with some not checked. */
  statusPartial: (checked: number, notChecked: number, horizon: ActionHorizonKey) => string;
  /** No repository could be checked at all. */
  statusNoneChecked: string;
  hintWork: (total: number, horizon: ActionHorizonKey) => string;
  hintClear: (horizon: ActionHorizonKey) => string;
  hintPartial: (checked: number, repos: number) => string;
  hintNoneChecked: string;
  /** Joins the folded count to the lead item's title. */
  top: string;
  acrossRepositories: string;
  leadAcross: string;
  leadIn: (alias: string) => string;
  allIn: (count: number, alias: string) => string;
  /** For a repository with more work than its Overview lists: names where it goes, not a count it cannot show. */
  openIn: (alias: string) => string;
  clearNote: string;
  /** `list` is "alias (reason), alias (reason)". */
  notIncluded: (list: string) => string;
}

const windowOf = (h: ActionHorizonKey) => (h === "week" ? "this week" : "this quarter");

export const WORKSPACE_NEXT_ACTIONS_COPY: WorkspaceNextActionsCopy = {
  title: "Do next",
  timeFrame: "Time frame",
  week: "Week",
  weekHint: "What each repository's 7 days of commits up to its last indexed commit changed",
  quarter: "Quarter",
  quarterHint: "What the 90 days up to each repository's last indexed commit say is worth planning",
  statusWork: (total, places, h) =>
    `${plural(total, "thing")} worth doing ${windowOf(h)}, across ${plural(places, "place")}.`,
  statusClear: (checked, h) =>
    `Nothing stands out ${windowOf(h)} in ${plural(checked, "repository", "repositories")}.`,
  statusPartial: (checked, notChecked, h) =>
    `Nothing stands out ${windowOf(h)} in the ${plural(checked, "repository", "repositories")} checked. ${formatNumber(notChecked)} not checked.`,
  statusNoneChecked: "No repository could be checked, so there is nothing to recommend yet.",
  hintWork: (total, h) => `${plural(total, "thing")} ${windowOf(h)}`,
  hintClear: (h) => `Nothing stands out ${windowOf(h)}`,
  hintPartial: (checked, repos) =>
    `${formatNumber(checked)} of ${plural(repos, "repository", "repositories")} checked`,
  hintNoneChecked: "No repository checked",
  top: " · top: ",
  acrossRepositories: "Across repositories",
  leadAcross: "across repositories",
  leadIn: (alias) => `in ${alias}`,
  allIn: (count, alias) => `All ${formatNumber(count)} in ${alias}`,
  openIn: (alias) => `Open Do next in ${alias}`,
  clearNote: "Each repository's own Overview lists what it checked and why nothing came up.",
  notIncluded: (list) => `Not included: ${list}.`,
};

/**
 * Which repositories the list covers. A clean result is a claim about the
 * code only when every repository was checked; with some unavailable it is a
 * claim about the ones that were, and with none it is no claim at all.
 */
export function actionsCoverage(data: WorkspaceActionsResponse): {
  checked: number;
  notChecked: WorkspaceRepoActions[];
} {
  return {
    checked: data.repos.filter((r) => r.status === "available").length,
    notChecked: data.repos.filter((r) => r.status === "unavailable"),
  };
}

/**
 * Rows a repository's Overview lists per time frame (the server's cap). "All
 * 265" would open on "Listing 20 of 265", so past this the link names its
 * destination instead of a count. Ceiling: raise with the server's cap.
 */
const REPO_LIST_CAP = 20;

function work(repo: WorkspaceRepoActions, horizon: ActionHorizonKey): number {
  return repo.horizons[horizon]?.total ?? 0;
}

function plural(n: number, noun: string, nouns = `${noun}s`): string {
  return `${formatNumber(n)} ${n === 1 ? noun : nouns}`;
}

/**
 * "Do next" for the whole workspace: the cross-repository actions first, then
 * each repository's lead actions under its name, most urgent repository first.
 * Each repository's rows are the same actions its own Overview shows, trimmed
 * to the two that lead, with a link to the rest.
 */
export function WorkspaceNextActions({
  data,
  hrefFor,
  repoHref,
  fileHref,
  contractsHref,
  loadPrompt,
  LinkComponent,
  copy,
}: WorkspaceNextActionsProps) {
  const c = { ...WORKSPACE_NEXT_ACTIONS_COPY, ...copy };
  const [horizon, setHorizon] = useState<ActionHorizonKey>(
    data.repos.some((r) => work(r, "week") > 0) ? "week" : "quarter",
  );
  const [opened, setOpened] = useState<{ action: NextAction; repoId: string } | null>(
    null,
  );
  const Link = LinkComponent ?? "a";
  const { openActionPrompt, promptModal } = useActionPrompt();
  const openedRepoId = opened?.repoId;
  const loadActionPrompt = useCallback(
    (action: NextAction, flavor: AiPromptFlavor) => loadPrompt!(openedRepoId!, action, flavor),
    [loadPrompt, openedRepoId],
  );

  const available = data.repos.filter((r) => r.status === "available");
  const withWork = available
    .filter((r) => work(r, horizon) > 0)
    .sort(
      (a, b) =>
        (b.horizons[horizon]?.by_tier.act_now ?? 0) - (a.horizons[horizon]?.by_tier.act_now ?? 0) ||
        work(b, horizon) - work(a, horizon),
    );
  const total = withWork.reduce((n, r) => n + work(r, horizon), 0) + data.cross_repo.length;
  const { checked, notChecked: unavailable } = actionsCoverage(data);
  const places = withWork.length + (data.cross_repo.length ? 1 : 0);

  // Nothing found is only "clear" when every repository was checked.
  const status =
    total > 0
      ? c.statusWork(total, places, horizon)
      : checked === 0
        ? c.statusNoneChecked
        : unavailable.length > 0
          ? c.statusPartial(checked, unavailable.length, horizon)
          : c.statusClear(checked, horizon);

  // The item the open list leads with, so the folded heading still names it.
  const leadCross = data.cross_repo[0];
  const leadRepo = withWork[0];
  const leadAction = leadRepo?.horizons[horizon]?.actions[0];
  const lead = leadCross
    ? { title: leadCross.title, where: c.leadAcross }
    : leadAction && leadRepo
      ? { title: leadAction.title, where: c.leadIn(leadRepo.alias) }
      : null;

  return (
    // Folded by default: on a workspace the list runs two actions per
    // repository and pushed the repositories themselves off the first screen.
    // The heading keeps the count and the lead item, so nothing is hidden
    // without saying what is behind it.
    <OverviewSection
      title={c.title}
      collapsible
      defaultOpen={false}
      // Folded-only: once open, the status line and the first row say the same.
      hint={
        <span className="[overflow-wrap:anywhere] group-data-[open=true]/section:hidden">
          {total > 0 ? (
            <>
              {c.hintWork(total, horizon)}
              {lead && (
                <>
                  {c.top}
                  <span className="text-[var(--color-text-secondary)]">
                    {renderActionTitle(lead.title)}
                  </span>
                  {` ${lead.where}`}
                </>
              )}
            </>
          ) : checked === 0 ? (
            c.hintNoneChecked
          ) : unavailable.length > 0 ? (
            c.hintPartial(checked, data.repos.length)
          ) : (
            c.hintClear(horizon)
          )}
        </span>
      }
    >
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <p className="max-w-[62ch] text-xs leading-relaxed text-[var(--color-text-tertiary)]">
          {status}
        </p>
        <Segmented
          label={c.timeFrame}
          value={horizon}
          options={[
            { value: "week", label: c.week, hint: c.weekHint },
            { value: "quarter", label: c.quarter, hint: c.quarterHint },
          ]}
          onChange={setHorizon}
        />
      </div>
      <div className="flex flex-col gap-5">
        {data.cross_repo.length > 0 && (
          <div className="flex flex-col">
            <h3 className="pb-1 font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
              {c.acrossRepositories}
            </h3>
            <ul className="flex flex-col divide-y divide-[var(--color-border-default)]">
              {data.cross_repo.map((c) => (
                <li key={c.kind} className="py-3.5">
                  <p className="text-[15px] font-semibold leading-snug text-[var(--color-text-primary)]">
                    <Link
                      href={contractsHref}
                      className="rounded hover:text-[var(--color-accent-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
                    >
                      {renderActionTitle(c.title)}
                    </Link>
                  </p>
                  <p className="mt-1 max-w-[72ch] text-xs leading-relaxed text-[var(--color-text-secondary)]">
                    {c.impact}
                  </p>
                </li>
              ))}
            </ul>
          </div>
        )}

        {withWork.map((repo) => {
          const h = repo.horizons[horizon];
          const repoId = repo.repo_id!;
          return (
            <div key={repo.alias} className="flex flex-col">
              <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 pb-1">
                <h3 className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
                  {repo.alias}
                </h3>
                <Link
                  href={repoHref(repoId, horizon)}
                  className="rounded text-xs text-[var(--color-accent-primary)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
                >
                  {work(repo, horizon) <= REPO_LIST_CAP
                    ? c.allIn(work(repo, horizon), repo.alias)
                    : c.openIn(repo.alias)}
                </Link>
              </div>
              <ul className="flex flex-col divide-y divide-[var(--color-border-default)]">
                {(h?.actions ?? []).map((action) => (
                  <ActionRow
                    key={action.id}
                    action={action}
                    selected={opened?.action.id === action.id && opened.repoId === repoId}
                    onOpen={() => setOpened({ action, repoId })}
                    onPrompt={
                      loadPrompt
                        ? () => openActionPrompt(action, (a, flavor) => loadPrompt(repoId, a, flavor))
                        : undefined
                    }
                  />
                ))}
              </ul>
            </div>
          );
        })}

        {total === 0 && checked > 0 && unavailable.length === 0 && (
          <p className="text-sm text-[var(--color-text-secondary)]">{c.clearNote}</p>
        )}

        {unavailable.length > 0 && (
          <p className="text-xs text-[var(--color-text-tertiary)]">
            {c.notIncluded(
              unavailable
                .map((r) => `${r.alias} (${r.reason.replace(/\.$/, "").toLowerCase()})`)
                .join(", "),
            )}
          </p>
        )}
      </div>

      <ActionDrawer
        action={opened?.action ?? null}
        onClose={() => setOpened(null)}
        evidenceHref={opened ? hrefFor(opened.repoId, opened.action) : null}
        fileHref={opened && fileHref ? (path) => fileHref(opened.repoId, path) : undefined}
        loadPrompt={loadPrompt ? loadActionPrompt : undefined}
        LinkComponent={LinkComponent}
        renderTitle={renderActionTitle}
      />
      {promptModal}
    </OverviewSection>
  );
}
