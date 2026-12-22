"use client";

import { useCallback, useId, useState, type ElementType } from "react";
import type {
  ActionHorizonKey,
  NextAction,
  WorkspaceActionsResponse,
  WorkspaceCrossRepoAction,
  WorkspaceRepoActions,
} from "@repowise-dev/types/actions";

import type { AiPromptFlavor } from "../health/ai-prompt-builder";
import { ActionDrawer } from "../overview/action-drawer";
import { RowPromptAction } from "../health/row-prompt-action";
import { SeverityMark } from "../health/severity-mark";
import {
  ActionRow,
  renderActionTitle,
  useActionPrompt,
  type NextActionsCopy,
} from "../overview/next-actions";
import { CLICKABLE_ROW_CLS, clickableRowProps } from "../shared/responsive-table";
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
  /** The full list's rows' words, as the repository Overview words them. */
  rowCopy?: Partial<NextActionsCopy> | undefined;
}

export interface WorkspaceNextActionsCopy {
  title: string;
  timeFrame: string;
  week: string;
  weekHint: string;
  quarter: string;
  quarterHint: string;
  /** Work found, across the repositories it touches. */
  statusWork: (total: number, repos: number, horizon: ActionHorizonKey) => string;
  /** Nothing found, and every repository was checked. */
  statusClear: (checked: number, horizon: ActionHorizonKey) => string;
  /** Nothing found in the repositories checked, with some not checked. */
  statusPartial: (checked: number, notChecked: number, horizon: ActionHorizonKey) => string;
  /** No repository could be checked at all. */
  statusNoneChecked: string;
  acrossRepositories: string;
  /** Says how the opening rows were picked: one per repository, not a global rank. */
  previewCaption: string;
  /** The same, when cross-repository work leads the rows. */
  previewCaptionCross: string;
  /** Opens the per-repository list, which holds each repository's lead actions, not all of them. */
  showAll: string;
  hideAll: string;
  openRow: (title: string) => string;
  allIn: (count: number, alias: string) => string;
  /** For a repository with more work than its Overview lists: names where it goes, not a count it cannot show. */
  openIn: (alias: string) => string;
  clearNote: string;
  /** `list` is "alias (reason), alias (reason)". */
  notIncluded: (list: string) => string;
}

// Named as the tabs read. The line names the time frame, not where the work came
// from: a live secret or a cross-repository change is listed in both, and each
// repository's window ends at its own last indexed commit.
const windowOf = (h: ActionHorizonKey) => `the ${h === "week" ? 7 : 90}-day time frame`;

export const WORKSPACE_NEXT_ACTIONS_COPY: WorkspaceNextActionsCopy = {
  title: "Do next",
  timeFrame: "Time frame",
  week: "7 days",
  weekHint: "What each repository's 7 days of commits up to its last indexed commit changed",
  quarter: "90 days",
  quarterHint: "What the 90 days up to each repository's last indexed commit say is worth planning",
  statusWork: (total, repos, h) =>
    `${plural(total, "recommended action")} in ${windowOf(h)} across ${plural(repos, "repository", "repositories")}.`,
  statusClear: (checked, h) =>
    `Nothing stands out in ${windowOf(h)} across ${plural(checked, "repository", "repositories")}.`,
  statusPartial: (checked, notChecked, h) =>
    `Nothing stands out in ${windowOf(h)} in the ${plural(checked, "repository", "repositories")} checked. ${formatNumber(notChecked)} not checked.`,
  statusNoneChecked: "No repository could be checked, so there is nothing to recommend yet.",
  acrossRepositories: "Across repositories",
  previewCaption: "The top recommendation in each repository, most urgent first.",
  previewCaptionCross: "Cross-repository work first, then the top recommendation in each repository.",
  showAll: "More, by repository",
  hideAll: "Show fewer",
  openRow: (title) => `Open ${title}`,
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

/** Rows the opening shows before the full list. */
const PREVIEW = 3;

type PreviewItem =
  | { kind: "cross"; key: string; action: WorkspaceCrossRepoAction }
  | { kind: "repo"; key: string; alias: string; repoId: string; action: NextAction };

const WHERE =
  "shrink-0 font-mono text-[11px] uppercase tracking-[0.08em] text-[var(--color-text-tertiary)] [overflow-wrap:anywhere] sm:w-28";

/**
 * One recommendation in the opening three: where, what, and the agent prompt.
 * The impact, effort and evidence live in the drawer the row opens. On a phone
 * the repository sits above the title and the prompt drops beneath it.
 */
function PreviewRow({
  where,
  action,
  openLabel,
  severityLabel,
  selected,
  onOpen,
  onPrompt,
}: {
  where: string;
  action: NextAction;
  openLabel: string;
  severityLabel?: string | undefined;
  selected: boolean;
  onOpen: () => void;
  onPrompt?: (() => void) | undefined;
}) {
  return (
    <li
      aria-label={openLabel}
      aria-current={selected ? "true" : undefined}
      className={`${CLICKABLE_ROW_CLS} group/row flex flex-col gap-1 px-1 py-2.5 sm:flex-row sm:items-center sm:gap-4 ${
        selected ? "bg-[var(--color-bg-elevated)]" : "hover:bg-[var(--color-bg-elevated)]"
      }`}
      {...clickableRowProps(onOpen)}
    >
      <span className={WHERE}>{where}</span>
      <div className="flex min-w-0 flex-1 items-baseline gap-2">
        {action.tier === "act_now" && (
          <SeverityMark
            severity={action.severity}
            label={severityLabel}
            className="translate-y-[-1px]"
          />
        )}
        <p className="min-w-0 text-sm font-medium leading-snug text-[var(--color-text-primary)] [text-wrap:pretty] group-hover/row:text-[var(--color-accent-primary)]">
          {renderActionTitle(action.title)}
        </p>
      </div>
      {onPrompt && (
        <RowPromptAction subject={action.title.replace(/`/g, "")} onClick={onPrompt} />
      )}
    </li>
  );
}

/**
 * "Do next" for the whole workspace: three rows up front (the cross-repository
 * work, then each repository's lead action, most urgent repository first) and
 * one disclosure for the full list, which groups every repository's actions
 * under its name with a link to the rest on its own Overview.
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
  rowCopy,
}: WorkspaceNextActionsProps) {
  const c = { ...WORKSPACE_NEXT_ACTIONS_COPY, ...copy };
  const [horizon, setHorizon] = useState<ActionHorizonKey>(
    data.repos.some((r) => work(r, "week") > 0) ? "week" : "quarter",
  );
  const [opened, setOpened] = useState<{ action: NextAction; repoId: string } | null>(
    null,
  );
  const [showAll, setShowAll] = useState(false);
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
  // Repositories the work touches, cross-repository work included.
  const places = new Set([
    ...withWork.map((r) => r.alias),
    ...data.cross_repo.flatMap((x) => x.repos),
  ]).size;

  // Nothing found is only "clear" when every repository was checked.
  const status =
    total > 0
      ? c.statusWork(total, places, horizon)
      : checked === 0
        ? c.statusNoneChecked
        : unavailable.length > 0
          ? c.statusPartial(checked, unavailable.length, horizon)
          : c.statusClear(checked, horizon);

  // The preview: the cross-repository work, then each repository's lead
  // action, most urgent repository first, three in all. One per repository,
  // so the caption says so rather than passing it off as a global ranking.
  const preview: PreviewItem[] = [
    ...data.cross_repo.map((x): PreviewItem => ({ kind: "cross", key: x.kind, action: x })),
    ...withWork.flatMap((repo): PreviewItem[] => {
      const action = repo.horizons[horizon]?.actions[0];
      return action && repo.repo_id
        ? [{ kind: "repo", key: `${repo.alias}:${action.id}`, alias: repo.alias, repoId: repo.repo_id, action }]
        : [];
    }),
  ].slice(0, PREVIEW);
  const listId = useId();

  return (
    // Open, and led by three rows: a folded heading that named one item and a
    // count read as too vague to trust, and the open list ran two actions per
    // repository. The full list is one disclosure below the three.
    <OverviewSection
      id="workspace-do-next"
      title={c.title}
      description={status}
      action={
        <Segmented
          label={c.timeFrame}
          value={horizon}
          options={[
            { value: "week", label: c.week, hint: c.weekHint },
            { value: "quarter", label: c.quarter, hint: c.quarterHint },
          ]}
          onChange={(h) => {
            setHorizon(h);
            setOpened(null);
            // A new time frame starts on its three rows; an open list from the
            // last one could outlive the button that closes it.
            setShowAll(false);
          }}
        />
      }
    >
      {preview.length > 0 && (
        <div className="flex flex-col">
          <p className="pb-1 text-xs text-[var(--color-text-tertiary)]">
            {preview[0]?.kind === "cross" ? c.previewCaptionCross : c.previewCaption}
          </p>
          <ul className="flex flex-col divide-y divide-[var(--color-border-default)] border-y border-[var(--color-border-default)]">
            {preview.map((item) =>
              item.kind === "cross" ? (
                <li key={item.key} className="flex flex-col gap-1 px-1 py-2.5 sm:flex-row sm:items-baseline sm:gap-4">
                  <span className={WHERE}>{c.acrossRepositories}</span>
                  <Link
                    href={contractsHref}
                    className="min-w-0 flex-1 rounded text-sm font-medium leading-snug text-[var(--color-text-primary)] hover:text-[var(--color-accent-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
                  >
                    {renderActionTitle(item.action.title)}
                  </Link>
                </li>
              ) : (
                <PreviewRow
                  key={item.key}
                  where={item.alias}
                  action={item.action}
                  openLabel={c.openRow(`${item.action.title.replace(/`/g, "")} (${item.alias})`)}
                  severityLabel={rowCopy?.severity?.(item.action.severity)}
                  selected={opened?.action.id === item.action.id && opened.repoId === item.repoId}
                  onOpen={() => setOpened({ action: item.action, repoId: item.repoId })}
                  onPrompt={
                    loadPrompt
                      ? () =>
                          openActionPrompt(item.action, (a, flavor) =>
                            loadPrompt(item.repoId, a, flavor),
                          )
                      : undefined
                  }
                />
              ),
            )}
          </ul>
        </div>
      )}

      {total === 0 && checked > 0 && unavailable.length === 0 && (
        <p className="text-sm text-[var(--color-text-secondary)]">{c.clearNote}</p>
      )}

      {total > preview.length && (
        <div>
          <button
            type="button"
            aria-expanded={showAll}
            aria-controls={listId}
            onClick={() => setShowAll((v) => !v)}
            className="rounded text-xs font-medium text-[var(--color-accent-primary)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
          >
            {showAll ? c.hideAll : c.showAll}
          </button>
        </div>
      )}

      <div id={listId} hidden={!showAll} className="flex flex-col gap-5">
        {showAll && (
          <FullList
            data={data}
            withWork={withWork}
            horizon={horizon}
            copy={c}
            rowCopy={rowCopy}
            Link={Link}
            repoHref={repoHref}
            contractsHref={contractsHref}
            isOpened={(id, repoId) => opened?.action.id === id && opened.repoId === repoId}
            onOpen={(action, repoId) => setOpened({ action, repoId })}
            onPrompt={
              loadPrompt
                ? (action, repoId) =>
                    openActionPrompt(action, (a, flavor) => loadPrompt(repoId, a, flavor))
                : undefined
            }
          />
        )}
      </div>

      {unavailable.length > 0 && (
        <p className="text-xs text-[var(--color-text-tertiary)]">
          {c.notIncluded(
            unavailable
              .map((r) => `${r.alias} (${r.reason.replace(/\.$/, "").toLowerCase()})`)
              .join(", "),
          )}
        </p>
      )}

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

/**
 * The per-repository list behind the disclosure: cross-repository work, then
 * each repository's lead actions under its name with a link to the rest on
 * its own Overview.
 */
function FullList({
  data,
  withWork,
  horizon,
  copy: c,
  rowCopy,
  Link,
  repoHref,
  contractsHref,
  isOpened,
  onOpen,
  onPrompt,
}: {
  data: WorkspaceActionsResponse;
  withWork: WorkspaceRepoActions[];
  horizon: ActionHorizonKey;
  copy: WorkspaceNextActionsCopy;
  rowCopy: Partial<NextActionsCopy> | undefined;
  Link: ElementType;
  repoHref: (repoId: string, horizon: ActionHorizonKey) => string;
  contractsHref: string;
  isOpened: (actionId: string, repoId: string) => boolean;
  onOpen: (action: NextAction, repoId: string) => void;
  onPrompt: ((action: NextAction, repoId: string) => void) | undefined;
}) {
  return (
    <>
      {data.cross_repo.length > 0 && (
        <div className="flex flex-col">
          <h3 className="pb-1 font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
            {c.acrossRepositories}
          </h3>
          <ul className="flex flex-col divide-y divide-[var(--color-border-default)]">
            {data.cross_repo.map((x) => (
              <li key={x.kind} className="py-3.5">
                <p className="text-[15px] font-semibold leading-snug text-[var(--color-text-primary)]">
                  <Link
                    href={contractsHref}
                    className="rounded hover:text-[var(--color-accent-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
                  >
                    {renderActionTitle(x.title)}
                  </Link>
                </p>
                <p className="mt-1 max-w-[72ch] text-xs leading-relaxed text-[var(--color-text-secondary)]">
                  {x.impact}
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
                  copy={rowCopy}
                  selected={isOpened(action.id, repoId)}
                  onOpen={() => onOpen(action, repoId)}
                  onPrompt={onPrompt ? () => onPrompt(action, repoId) : undefined}
                />
              ))}
            </ul>
          </div>
        );
      })}
    </>
  );
}
