"use client";

import { useId, useState, type ComponentType, type ElementType, type ReactNode } from "react";
import {
  BookOpen,
  FlaskConical,
  Gauge,
  GitCommitHorizontal,
  HeartPulse,
  Lightbulb,
  Link2,
  ListChecks,
  Shield,
  Wrench,
} from "lucide-react";
import type {
  ActionHorizonKey,
  NextAction,
  WorkspaceActionsResponse,
  WorkspaceCrossRepoAction,
  WorkspaceRepoActions,
} from "@repowise-dev/types/actions";

import type { AiPromptFlavor } from "../health/ai-prompt-builder";
import { RowPromptAction } from "../health/row-prompt-action";
import {
  ACTION_ROW,
  ActionEffort,
  ActionMark,
  ActionText,
  NEXT_ACTIONS_COPY,
  actionLocation,
  renderActionTitle,
  useActionPrompt,
  type NextActionsCopy,
} from "../overview/next-actions";
import { OverviewSection } from "../overview/section";
import { ACTION_LINK } from "../shared/link-styles";
import { Segmented } from "../shared/segmented";
import { formatNumber } from "../lib/format";
import { NAME_LINK } from "./page-section";

export interface WorkspaceNextActionsProps {
  data: WorkspaceActionsResponse;
  /** Where one repository's action points, given that repository's id. */
  hrefFor: (repoId: string, action: NextAction) => string | null;
  /**
   * Where one repository's full list lives, opened on the time frame shown
   * here. The local app points it at the Overview's "Do next", expanded.
   */
  repoHref: (repoId: string, horizon: ActionHorizonKey) => string;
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
  /** Said above the first steps when none came from the 7 days. */
  fromQuarter: string;
  /** Nothing found, and every repository was checked. */
  statusClear: (checked: number, horizon: ActionHorizonKey) => string;
  /** Nothing found in the repositories checked, with some not checked. */
  statusPartial: (checked: number, notChecked: number, horizon: ActionHorizonKey) => string;
  /** No repository could be checked at all. */
  statusNoneChecked: string;
  acrossRepositories: string;
  /** Opens the per-repository list, which holds each repository's lead actions, not all of them. */
  showAll: string;
  hideAll: string;
  allIn: (count: number, alias: string) => string;
  /** For a repository with more work than its Overview lists: names where it goes, not a count it cannot show. */
  openIn: (alias: string) => string;
  clearNote: string;
  /** `list` is "alias (reason), alias (reason)". */
  notIncluded: (list: string) => string;
  /** The rows' own words, shared with a repository's list. */
  rows?: Partial<NextActionsCopy> | undefined;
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
  fromQuarter: "From the last 90 days of commits.",
  statusClear: (checked, h) =>
    `Nothing stands out in ${windowOf(h)} across ${plural(checked, "repository", "repositories")}.`,
  statusPartial: (checked, notChecked, h) =>
    `Nothing stands out in ${windowOf(h)} in the ${plural(checked, "repository", "repositories")} checked. ${formatNumber(notChecked)} not checked.`,
  statusNoneChecked: "No repository could be checked, so there is nothing to recommend yet.",
  acrossRepositories: "Across repositories",
  showAll: "All next steps",
  hideAll: "Show fewer",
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

/** Rows shown before the full list. */
const PREVIEW = 3;

export type WorkspaceStep =
  | { kind: "cross"; key: string; action: WorkspaceCrossRepoAction }
  | { kind: "repo"; key: string; alias: string; repoId: string; action: NextAction };

/** The week when it holds any work, else the 90 days. */
export function leadHorizon(data: WorkspaceActionsResponse): ActionHorizonKey {
  return data.repos.some((r) => work(r, "week") > 0) ? "week" : "quarter";
}

/** Repositories with work in the time frame, the ones with urgent work first. */
function reposWithWork(data: WorkspaceActionsResponse, horizon: ActionHorizonKey): WorkspaceRepoActions[] {
  return data.repos
    .filter((r) => r.status === "available" && work(r, horizon) > 0)
    .sort(
      (a, b) =>
        (b.horizons[horizon]?.by_tier.act_now ?? 0) - (a.horizons[horizon]?.by_tier.act_now ?? 0) ||
        work(b, horizon) - work(a, horizon),
    );
}

const LIST_HEAD = "text-xs font-semibold text-[var(--color-text-primary)] [overflow-wrap:anywhere]";

const crossStep = (action: WorkspaceCrossRepoAction): WorkspaceStep => ({ kind: "cross", key: action.kind, action });

/** The actions sent for one repository, which lead its own list. */
function repoSteps(repo: WorkspaceRepoActions, horizon: ActionHorizonKey): WorkspaceStep[] {
  const { alias, repo_id: repoId } = repo;
  if (!repoId) return [];
  return (repo.horizons[horizon]?.actions ?? []).map((action) => ({
    kind: "repo",
    key: `${alias}:${action.id}`,
    alias,
    repoId,
    action,
  }));
}

/**
 * The few steps to show first: cross-repository work, then each repository's
 * lead action. One per repository, not a ranking across them. Cross-repository
 * work leaves a place for a repository's step when there is one.
 */
export function leadSteps(data: WorkspaceActionsResponse, horizon: ActionHorizonKey): WorkspaceStep[] {
  const own = reposWithWork(data, horizon).flatMap((repo) => repoSteps(repo, horizon).slice(0, 1));
  const cross = data.cross_repo.map(crossStep).slice(0, own.length > 0 ? PREVIEW - 1 : PREVIEW);
  return [...cross, ...own].slice(0, PREVIEW);
}

/** The sidebar's icon for the page an action's evidence is on. */
const SURFACE_ICON: Record<string, ComponentType<{ className?: string; strokeWidth?: number }>> = {
  file: HeartPulse,
  dead_code: HeartPulse,
  findings: Wrench,
  performance: Gauge,
  security: Shield,
  doc_drift: BookOpen,
  decisions: Lightbulb,
  commits: GitCommitHorizontal,
  coverage: FlaskConical,
  setup: ListChecks,
};

/** An action's impact down to its first reason; its own page has the rest. */
function firstReason(impact: string): string {
  const cut = impact.split("; ")[0]!;
  return cut === impact ? impact : `${cut}.`;
}

/** One step as the workspace report prints it: what to do, why, and whose it is. */
export function WorkspaceStepRow({
  step,
  href,
  LinkComponent,
  footer,
  onPrompt,
  full = false,
}: {
  step: WorkspaceStep;
  href: string | null;
  LinkComponent?: ElementType | undefined;
  /** The repositories it belongs to, or its owner. */
  footer: ReactNode;
  onPrompt?: (() => void) | undefined;
  /** Give every reason, not the first alone. */
  full?: boolean;
}) {
  const Link = LinkComponent ?? "a";
  const Icon = step.kind === "cross" ? Link2 : (SURFACE_ICON[step.action.surface] ?? ListChecks);
  const title = renderActionTitle(step.action.title);
  return (
    <li className="group/row grid grid-cols-[18px_minmax(0,1fr)] gap-x-3 border-b border-[var(--color-border-default)] py-3">
      <Icon aria-hidden className="mt-0.5 size-[18px] text-[var(--color-text-secondary)]" strokeWidth={1.75} />
      <div className="min-w-0 [overflow-wrap:anywhere]">
        <h3 className="text-[15px] font-semibold leading-snug text-[var(--color-text-primary)]">
          {href ? (
            <Link href={href} className={NAME_LINK}>
              {title}
            </Link>
          ) : (
            title
          )}
        </h3>
        <p className="mt-0.5 text-[13.5px] leading-relaxed text-[var(--color-text-secondary)]">
          {renderActionTitle(full ? step.action.impact : firstReason(step.action.impact))}
        </p>
        <div className="mt-1 flex min-h-6 flex-wrap items-center justify-between gap-x-3 text-xs text-[var(--color-text-primary)]">
          <span>{footer}</span>
          {onPrompt && (
            <span className="print:hidden">
              <RowPromptAction subject={step.action.title.replace(/`/g, "")} onClick={onPrompt} />
            </span>
          )}
        </div>
      </div>
    </li>
  );
}

const FOCUS =
  "rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";

/**
 * "Do next" for the whole workspace: three steps, and one disclosure for the
 * full list, which groups every repository's actions under its name with a
 * link to the rest on its own Overview.
 */
export function WorkspaceNextActions({
  data,
  hrefFor,
  repoHref,
  contractsHref,
  loadPrompt,
  LinkComponent,
  copy,
}: WorkspaceNextActionsProps) {
  const c = { ...WORKSPACE_NEXT_ACTIONS_COPY, ...copy };
  const rowCopy = { ...NEXT_ACTIONS_COPY, ...c.rows };
  const lead = leadHorizon(data);
  const steps = leadSteps(data, lead);
  // The full list's own time frame; the first steps stay as they were read.
  const [horizon, setHorizon] = useState<ActionHorizonKey>(lead);
  const [showAll, setShowAll] = useState(false);
  const Link = LinkComponent ?? "a";
  const { openActionPrompt, promptModal } = useActionPrompt();
  const promptFor = loadPrompt
    ? (action: NextAction, repoId: string) =>
        openActionPrompt(action, (a, flavor) => loadPrompt(repoId, a, flavor))
    : undefined;

  const { checked, notChecked: unavailable } = actionsCoverage(data);
  const nothingIn = (h: ActionHorizonKey) =>
    checked === 0
      ? c.statusNoneChecked
      : // Nothing found is only "clear" when every repository was checked.
        unavailable.length > 0
        ? c.statusPartial(checked, unavailable.length, h)
        : c.statusClear(checked, h);
  const found = data.repos.reduce((n, r) => n + work(r, "week") + work(r, "quarter"), data.cross_repo.length);
  const more = found > steps.length;
  const listed = reposWithWork(data, horizon);
  const idOf = new Map(data.repos.map((r) => [r.alias, r.repo_id]));
  const repoLink = (alias: string, repoId: string | null | undefined) =>
    repoId ? (
      <Link href={repoHref(repoId, lead)} className={NAME_LINK}>
        {alias}
      </Link>
    ) : (
      alias
    );
  const titleOf = (action: { title: string }, href: string | null) => {
    const title = renderActionTitle(action.title);
    return href ? (
      <Link href={href} className={NAME_LINK}>
        {title}
      </Link>
    ) : (
      title
    );
  };
  /** `inList`: under its repository's name, so the row does not say it again. */
  const row = (step: WorkspaceStep, inList = false) =>
    step.kind === "cross" ? (
      <li key={step.key} className={ACTION_ROW}>
        <ActionText
          titleAs="h3"
          title={titleOf(step.action, contractsHref)}
          owner={step.action.repos.map((alias, i) => (
            <span key={alias}>
              {i > 0 && ", "}
              {repoLink(alias, idOf.get(alias))}
            </span>
          ))}
          impact={step.action.impact}
        />
      </li>
    ) : (
      <li key={step.key} className={ACTION_ROW}>
        <ActionText
          titleAs="h3"
          title={titleOf(step.action, hrefFor(step.repoId, step.action))}
          mark={<ActionMark action={step.action} copy={rowCopy} />}
          owner={inList ? null : repoLink(step.alias, step.repoId)}
          path={actionLocation(step.action)}
          impact={step.action.impact}
        />
        <div className="ml-auto flex shrink-0 items-center gap-2 print:hidden">
          <ActionEffort action={step.action} copy={rowCopy} />
          {promptFor && (
            <RowPromptAction
              subject={step.action.title.replace(/`/g, "")}
              onClick={() => promptFor(step.action, step.repoId)}
            />
          )}
        </div>
      </li>
    );
  const listId = useId();
  const rows = "m-0 flex list-none flex-col divide-y divide-[var(--color-border-default)] p-0";

  return (
    <OverviewSection
      id="workspace-do-next"
      title={c.title}
      {...(lead === "quarter" && steps.some((s) => s.kind === "repo") ? { description: c.fromQuarter } : {})}
    >
      {steps.length > 0 ? (
        <ul className={rows}>
          {steps.map((step) => row(step))}
        </ul>
      ) : (
        <p className="m-0 text-sm text-[var(--color-text-secondary)]">
          {nothingIn(lead)}
          {checked > 0 && unavailable.length === 0 && ` ${c.clearNote}`}
        </p>
      )}

      {steps.length > 0 && more && (
        <button
          type="button"
          aria-expanded={showAll}
          aria-controls={listId}
          onClick={() => setShowAll((v) => !v)}
          className={`self-start text-xs ${FOCUS} ${ACTION_LINK}`}
        >
          {showAll ? c.hideAll : c.showAll}
        </button>
      )}

      <div id={listId} hidden={!showAll} className="flex flex-col gap-5">
        {showAll && (
          <>
            <Segmented
              label={c.timeFrame}
              value={horizon}
              options={[
                { value: "week", label: c.week, hint: c.weekHint },
                { value: "quarter", label: c.quarter, hint: c.quarterHint },
              ]}
              onChange={setHorizon}
            />
            {listed.length === 0 && data.cross_repo.length === 0 && (
              <p className="m-0 text-sm text-[var(--color-text-secondary)]">{nothingIn(horizon)}</p>
            )}
            {data.cross_repo.length > 0 && (
              <div>
                <h3 className={LIST_HEAD}>{c.acrossRepositories}</h3>
                <ul className={rows}>{data.cross_repo.map((x) => row(crossStep(x)))}</ul>
              </div>
            )}
            {listed.map((repo) => (
              <div key={repo.alias}>
                <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
                  <h3 className={LIST_HEAD}>{repo.alias}</h3>
                  {repo.repo_id && (
                    <Link href={repoHref(repo.repo_id, horizon)} className={`text-xs ${FOCUS} ${ACTION_LINK}`}>
                      {work(repo, horizon) <= REPO_LIST_CAP
                        ? c.allIn(work(repo, horizon), repo.alias)
                        : c.openIn(repo.alias)}
                    </Link>
                  )}
                </div>
                <ul className={rows}>{repoSteps(repo, horizon).map((step) => row(step, true))}</ul>
              </div>
            ))}
          </>
        )}
      </div>

      {unavailable.length > 0 && (
        <p className="m-0 text-xs leading-relaxed text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">
          {c.notIncluded(
            unavailable
              .map((r) => `${r.alias} (${r.reason.replace(/\.$/, "").toLowerCase()})`)
              .join(", "),
          )}
        </p>
      )}

      {promptModal}
    </OverviewSection>
  );
}
