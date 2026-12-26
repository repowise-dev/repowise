"use client";

import { useCallback, useEffect, useId, useMemo, useState, type ElementType, type ReactNode } from "react";
import { BellOff, Check, ChevronRight, X } from "lucide-react";
import { toast } from "sonner";
import { SlashBreaks } from "../shared/file-path";
import { withInlineCode } from "../shared/inline-code";
import {
  ACTION_TIER_LABELS,
  ACTION_TIER_ORDER,
  type ActionHorizonKey,
  type ActionsResponse,
  type ActionStateValue,
  type ActionTier,
  type NextAction,
} from "@repowise-dev/types/actions";

import { AGENT_PROMPT_LABEL, useAiPromptAction } from "../health/ai-prompt-action";
import { AiPromptButton } from "../health/ai-prompt-button";
import type { AiPromptFlavor } from "../health/ai-prompt-builder";
import { EFFORT_LABEL } from "../health/labels";
import type { Severity } from "../health/tokens";
import { SeverityMark } from "../health/severity-mark";
import { RowOverflow } from "../shared/row-overflow";
import { Segmented } from "../shared/segmented";
import { ActionDrawer, type ActionDrawerProps } from "./action-drawer";
import { OverviewSection } from "./section";
import { formatNumber } from "../lib/format";
import { ACTION_LINK } from "../shared/link-styles";

/** Rows shown before "Show all"; the response carries up to 20 per horizon. */
const PREVIEW = 5;

export interface NextActionsProps {
  /** `null` when the server predates actions; the section then renders nothing. */
  data: ActionsResponse | null;
  hrefFor: (action: NextAction) => string | null;
  /** A file's own page, for the files an opened action names. */
  fileHref?: ((path: string) => string | null) | undefined;
  /**
   * Persist a dismissal, snooze, done, or (null) an undo. Omit to hide those verbs.
   * The sentence over the list is the server's, so pass fresh `data` after a write.
   */
  onSetState?: (action: NextAction, state: ActionStateValue | null) => Promise<void>;
  /** An action's agent prompt as core renders it. Omit to hide the prompt. */
  loadPrompt?: ActionDrawerProps["loadPrompt"];
  /**
   * Replaces the sentence after the "Not checked" list. Omit for the default
   * `repowise update` hint; pass `null` to show only the list.
   */
  unavailableHint?: ReactNode | null;
  /** Show each command's CLI line in the drawer. Set false for a host with no CLI. */
  showCliCommands?: boolean;
  /**
   * Set false to start folded behind its heading, for a page where the list
   * would push everything else below the fold. Defaults to open.
   */
  defaultOpen?: boolean;
  /** Rows shown before "Show all". Defaults to 5. */
  preview?: number;
  /**
   * When set, a view with no work in either time frame renders only the title
   * and one quiet line, instead of the time frames and an empty list. The
   * line says how much was checked, from `copy`: every check ran
   * (`emptyComplete`), some could not run (`emptyPartial`, naming them), or
   * only setup steps are open (`emptySetup`, linking `setupHref`). A clean
   * result is never claimed for checks that did not run. The string itself is
   * no longer shown: "nothing to do" is only true when every check ran.
   */
  emptyLine?: string | undefined;
  /** The host's Setup page, linked from the setup-only empty line. */
  setupHref?: string | undefined;
  /**
   * The time frame to open on, and whether to list every row, for a deep link
   * that promised "all N" of a time frame (`?horizon=quarter&actions=all`).
   * Defaults to the week unless only the quarter has work, previewed.
   */
  initialHorizon?: ActionHorizonKey | undefined;
  initialExpanded?: boolean | undefined;
  /** Anchor for deep links (`#do-next`). Landing on it focuses the heading. */
  id?: string | undefined;
  LinkComponent?: ElementType | undefined;
  /** The list's own words. English by default; the actions' text is the server's. */
  copy?: Partial<NextActionsCopy> | undefined;
}

export interface NextActionsCopy {
  title: string;
  /** The folded heading, which carries the work count and any setup steps. */
  titleCount: (count: number, setup: number) => string;
  timeFrame: string;
  week: string;
  weekHint: string;
  quarter: string;
  quarterHint: string;
  tier: (tier: ActionTier) => string;
  allAnswered: string;
  showFewer: string;
  showAll: (count: number) => string;
  listing: (shown: number, total: number) => string;
  answered: (count: number) => string;
  /** `checks` is the comma-joined list of checks that did not run. */
  notChecked: (checks: string) => string;
  emptyChecks: (count: number) => string;
  /** No work in either time frame, and every check ran. */
  emptyComplete: (checks: number) => string;
  /** No work in the checks that ran; `missing` names the ones that did not. */
  emptyPartial: (checks: number, missing: string) => string;
  /** No check ran over this index, so nothing can be said about the code. */
  emptyUnchecked: string;
  /** No work, with setup steps open that would widen what is checked. */
  emptySetup: (checks: number, steps: number) => string;
  openSetup: string;
  undo: string;
  undoFailed: string;
  saveFailed: string;
  openDetails: string;
  markDone: string;
  markedDone: string;
  snooze: string;
  snoozed: string;
  dismiss: string;
  dismissed: string;
  effort: (effort: NextAction["effort"]) => string;
  worthCheck: string;
  inferred: string;
  moreFor: (title: string) => string;
  /** Undefined keeps SeverityMark's own word. */
  severity: (severity: Severity) => string | undefined;
}

export const NEXT_ACTIONS_COPY: NextActionsCopy = {
  title: "Do next",
  titleCount: (count, setup) =>
    `Do next · ${formatNumber(count)}${setup ? ` · ${plural(setup, "setup step")}` : ""}`,
  timeFrame: "Time frame",
  // Not "This week": the window ends at the last indexed commit, which on a
  // quiet repository is weeks back. The summary under the title names its day.
  week: "7 days",
  weekHint: "What the 7 days of commits up to the last indexed commit changed",
  quarter: "90 days",
  quarterHint: "What the 90 days up to the last indexed commit say is worth planning",
  tier: (tier) => ACTION_TIER_LABELS[tier] ?? tier,
  allAnswered: "You have answered everything listed here. Answers are kept until the facts change.",
  showFewer: "Show fewer",
  showAll: (count) => `Show all ${formatNumber(count)}`,
  listing: (shown, total) => `Listing ${formatNumber(shown)} of ${formatNumber(total)}.`,
  answered: (count) => `${plural(count, "action")} answered (done, snoozed or dismissed).`,
  notChecked: (checks) => `Not checked: ${checks}.`,
  emptyChecks: (count) =>
    `Repowise ran ${plural(count, "check")} over this index and none of them produced work for this time frame.`,
  emptyComplete: (checks) => `No priority fixes found. Repowise ran ${plural(checks, "check")} over this index.`,
  emptyPartial: (checks, missing) =>
    `No priority fixes in the ${plural(checks, "check")} that ran. Not checked: ${missing}.`,
  emptySetup: (checks, steps) =>
    `No priority fixes in the ${plural(checks, "check")} that ran. ${plural(steps, "setup step")} would let Repowise check more.`,
  emptyUnchecked: "Repowise has not run its checks over this index yet.",
  openSetup: "Open setup",
  undo: "Undo",
  undoFailed: "Could not undo",
  saveFailed: "Could not save that; the action is back in the list",
  openDetails: "Open details",
  markDone: "Mark done",
  markedDone: "Marked done. It returns if the facts change.",
  snooze: "Snooze for 14 days",
  snoozed: "Snoozed for 14 days",
  dismiss: "Dismiss",
  dismissed: "Dismissed. It returns if the facts change.",
  effort: (effort) => `${EFFORT_LABEL[effort]} effort`,
  worthCheck: "worth a check",
  inferred: "(inferred)",
  moreFor: (title) => `More for ${title}`,
  severity: () => undefined,
};

type ActionPromptLoader = (action: NextAction, flavor: AiPromptFlavor) => Promise<string>;

/**
 * The row-level "Copy prompt for your agent": opens the shared prompt modal on
 * one action's prompt. Render `promptModal` once beside the rows.
 */
export function useActionPrompt(): {
  openActionPrompt: (action: NextAction, load: ActionPromptLoader) => void;
  promptModal: ReactNode;
} {
  const { openPrompt, promptModal } = useAiPromptAction();
  const openActionPrompt = useCallback(
    (action: NextAction, load: ActionPromptLoader) =>
      openPrompt({
        title: action.title.replace(/`/g, ""),
        filePath: action.target.path || null,
        promptSource: (flavor) => load(action, flavor),
      }),
    [openPrompt],
  );
  return { openActionPrompt, promptModal };
}

export { withInlineCode as renderActionTitle };

// en-US grouping, as the server writes `{n:,}`, so a local sentence reads the same.
function plural(n: number, noun: string): string {
  return `${formatNumber(n)} ${noun}${n === 1 ? "" : "s"}`;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "Sep 28" from the anchor's own calendar day, never shifted into the viewer's timezone. */
function anchorDay(iso: string | null): string | null {
  const m = iso ? /^\d{4}-(\d{2})-(\d{2})/.exec(iso) : null;
  const month = m ? MONTHS[Number(m[1]) - 1] : undefined;
  return m && month ? `${month} ${Number(m[2])}` : null;
}

const workIn = (h: ActionsResponse["horizons"][ActionHorizonKey]) =>
  (h.by_tier.act_now ?? 0) + (h.by_tier.plan ?? 0);

/** The `improve_signal` rows: setup steps, counted beside the work, never in it. */
const setupIn = (h: ActionsResponse["horizons"][ActionHorizonKey]) => h.by_tier.improve_signal ?? 0;

/**
 * The sentence for a view that carries no `summary` (a server that predates
 * it). Same as the server's wording, from the same counts, so the line never
 * goes blank. A view with `summary` always wins.
 */
function fallbackSummary(data: ActionsResponse, horizon: ActionHorizonKey): string {
  const until = anchorDay(data.anchor);
  // Named as the tabs read, ending at the last indexed commit, as the server words it.
  const span = (days: number) => (until ? `in the ${days} days to ${until}` : `in the last ${days} days`);
  const week = span(7);
  const quarter = span(90);
  const window = `${horizon === "week" ? week : quarter}${until ? ", the last indexed commit" : ""}`;
  const work = workIn(data.horizons[horizon]);
  const steps = setupIn(data.horizons[horizon]);
  if (work === 0) {
    const setup = steps ? ` ${plural(steps, "setup step")} to finish.` : "";
    const other = workIn(data.horizons[horizon === "week" ? "quarter" : "week"]);
    if (other === 0) return `Nothing stands out ${window}.${setup}`;
    const tail =
      horizon === "week"
        ? `${other === 1 ? "is" : "are"} worth planning over 90 days`
        : `came up ${week}`;
    return `Nothing needs you ${window}. ${plural(other, "thing")} ${tail}.${setup}`;
  }
  const now = data.horizons[horizon].by_tier.act_now ?? 0;
  const setup = steps ? ` · ${plural(steps, "setup step")}` : "";
  return `${plural(work, "thing")} worth doing ${window}${now ? `, ${now} of them now` : ""}${setup}.`;
}

/**
 * What an empty view may honestly say. `partial` when a check could not run
 * (it wins: a clean result over missing checks is a statement about the tool,
 * not the code), `unchecked` when no check ran, `setup` when only setup steps
 * are open, else `complete`.
 */
export type ActionsEmptyState =
  | { kind: "unchecked"; missing: string[] }
  | { kind: "complete"; checks: number; answered: number }
  | { kind: "partial"; checks: number; missing: string[] }
  | { kind: "setup"; checks: number; steps: number };

export function emptyState(data: ActionsResponse): ActionsEmptyState {
  const checks = data.rules.filter((r) => r.status === "evaluated").length;
  // A store that could not be read, or a rule that reported itself unavailable.
  const missing = [
    ...new Set([
      ...Object.keys(data.unavailable),
      ...data.rules.filter((r) => r.status === "unavailable").map((r) => r.rule),
    ]),
  ];
  // No check ran at all: an empty list then says nothing about the code.
  if (checks === 0) return { kind: "unchecked", missing };
  if (missing.length > 0) return { kind: "partial", checks, missing };
  // The server's setup count when it read the setup facts, as the tab and sentence count.
  const steps = data.setup?.open ?? Math.max(setupIn(data.horizons.week), setupIn(data.horizons.quarter));
  if (steps > 0) return { kind: "setup", checks, steps };
  // Work the reader answered (done, snoozed, dismissed) is said beside the clean line.
  const answered = Math.max(data.horizons.week.hidden, data.horizons.quarter.hidden);
  return { kind: "complete", checks, answered };
}

/** The one quiet line for a view with no work, worded by what was checked. */
function EmptyLine({
  data,
  id,
  unavailableHint,
  setupHref,
  LinkComponent,
  copy: c,
}: {
  data: ActionsResponse;
  id?: string | undefined;
  unavailableHint?: ReactNode | null;
  setupHref?: string | undefined;
  LinkComponent?: ElementType | undefined;
  copy: NextActionsCopy;
}) {
  const empty = emptyState(data);
  let line: ReactNode;
  if (empty.kind === "partial") {
    line = (
      <>
        {c.emptyPartial(empty.checks, empty.missing.join(", ").replace(/_/g, " "))}
        {unavailableHint == null ? null : <> {unavailableHint}</>}
      </>
    );
  } else if (empty.kind === "setup") {
    line = (
      <>
        {c.emptySetup(empty.checks, empty.steps)}
        {setupHref ? (
          <>
            {" "}
            <SetupLink href={setupHref} LinkComponent={LinkComponent}>
              {c.openSetup}
            </SetupLink>
          </>
        ) : null}
      </>
    );
  } else if (empty.kind === "unchecked") {
    line = (
      <>
        {c.emptyUnchecked}
        {empty.missing.length > 0 ? ` ${c.notChecked(empty.missing.join(", ").replace(/_/g, " "))}` : null}
      </>
    );
  } else {
    line = empty.answered
      ? `${c.emptyComplete(empty.checks)} ${c.answered(empty.answered)}`
      : c.emptyComplete(empty.checks);
  }
  return (
    <OverviewSection title={c.title} {...(id ? { id } : {})}>
      <p className="m-0 text-sm text-[var(--color-text-secondary)]">{line}</p>
    </OverviewSection>
  );
}

function SetupLink({
  href,
  LinkComponent,
  children,
}: {
  href: string;
  LinkComponent?: ElementType | undefined;
  children: ReactNode;
}) {
  const A = LinkComponent ?? "a";
  return (
    <A
      href={href}
      className="rounded-sm font-medium text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
    >
      {children} <span aria-hidden>→</span>
    </A>
  );
}

/**
 * Landing on `#id` (an "All N" link from the workspace) puts focus on the
 * section heading's toggle, so keyboard and screen-reader users start at the
 * list. The compact (empty) form has no toggle, so its heading takes focus.
 */
function useLandOnAnchor(id: string | undefined) {
  useEffect(() => {
    if (!id || typeof window === "undefined" || window.location.hash !== `#${id}`) return;
    const section = document.getElementById(id);
    const heading = section?.querySelector<HTMLElement>("h2");
    const toggle = heading?.querySelector<HTMLElement>("button");
    if (heading && !toggle) heading.tabIndex = -1;
    (toggle ?? heading)?.focus({ preventScroll: true });
    section?.scrollIntoView?.({ block: "start" });
  }, [id]);
}

export function NextActions({
  data,
  hrefFor,
  fileHref,
  onSetState,
  loadPrompt,
  unavailableHint,
  showCliCommands,
  defaultOpen = true,
  preview = PREVIEW,
  emptyLine,
  setupHref,
  initialHorizon,
  initialExpanded = false,
  id,
  LinkComponent,
  copy,
}: NextActionsProps) {
  const c = { ...NEXT_ACTIONS_COPY, ...copy };
  // Open on the week unless it holds no work and the quarter does: a lone
  // "add a coverage report" is not a reason to show an empty week first.
  // Counts come from `data` alone, like the sentence, so the two agree; both
  // move when the host passes the re-read view after an answer.
  const work = (key: ActionHorizonKey) => (data ? workIn(data.horizons[key]) : 0);
  const setup = (key: ActionHorizonKey) => (data ? setupIn(data.horizons[key]) : 0);
  // A tab's figure is the work, then "+ N" setup steps, so it matches the list under it.
  const tabCount = (key: ActionHorizonKey) =>
    setup(key) ? `${work(key)} + ${setup(key)}` : String(work(key));
  const initial: ActionHorizonKey =
    initialHorizon ?? (work("week") === 0 && work("quarter") > 0 ? "quarter" : "week");
  const [horizon, setHorizon] = useState<ActionHorizonKey>(initial);
  const [expanded, setExpanded] = useState(initialExpanded);
  useLandOnAnchor(id);
  // Optimistic: a row the person answered leaves at once and comes back if the
  // write fails. Kept by id with the action, so "answered everything" still
  // knows its time frame once a re-read drops the row.
  const [answered, setAnswered] = useState<ReadonlyMap<string, NextAction>>(new Map());
  const [opened, setOpened] = useState<NextAction | null>(null);
  const { openActionPrompt, promptModal } = useActionPrompt();

  const rows = useMemo(
    () => (data ? data.horizons[horizon].actions.filter((a) => !answered.has(a.id)) : []),
    [data, horizon, answered],
  );
  if (!data) return null;
  if (emptyLine !== undefined && work("week") === 0 && work("quarter") === 0) {
    return (
      <EmptyLine
        data={data}
        id={id}
        unavailableHint={unavailableHint}
        setupHref={setupHref}
        LinkComponent={LinkComponent}
        copy={c}
      />
    );
  }

  const h = data.horizons[horizon];
  const shown = expanded ? rows : rows.slice(0, preview);
  const total = h.total - (h.actions.length - rows.length);
  const unavailable = Object.keys(data.unavailable);

  const answer = (action: NextAction, state: ActionStateValue, message: string) => {
    if (!onSetState) return;
    setAnswered((s) => new Map(s).set(action.id, action));
    const restore = () =>
      setAnswered((s) => {
        const next = new Map(s);
        next.delete(action.id);
        return next;
      });
    onSetState(action, state).then(
      () =>
        toast.success(message, {
          action: {
            label: c.undo,
            onClick: () => {
              restore();
              void onSetState(action, null).catch(() => toast.error(c.undoFailed));
            },
          },
        }),
      () => {
        restore();
        toast.error(c.saveFailed);
      },
    );
  };

  const timeFrame = (
    <Segmented
      label={c.timeFrame}
      value={horizon}
      options={[
        { value: "week", label: c.week, count: tabCount("week"), hint: c.weekHint },
        { value: "quarter", label: c.quarter, count: tabCount("quarter"), hint: c.quarterHint },
      ]}
      onChange={(v) => {
        setHorizon(v);
        setExpanded(false);
      }}
    />
  );

  return (
    <OverviewSection
      title={defaultOpen ? c.title : c.titleCount(work(horizon), setup(horizon))}
      description={data.summary?.[horizon] ?? fallbackSummary(data, horizon)}
      // Always foldable, open unless the host says otherwise. A folding
      // heading has no action slot (a control inside <summary> would toggle
      // it), so the time frame sits under the summary, above the list it
      // filters; folded, the title carries the count.
      collapsible
      defaultOpen={defaultOpen}
      {...(id ? { id } : {})}
    >
      {timeFrame}
      {shown.length === 0 && [...answered.values()].some((a) => a.horizons.includes(horizon)) ? (
        <p className="py-2 text-sm text-[var(--color-text-secondary)]">
          {c.allAnswered}
        </p>
      ) : shown.length === 0 ? (
        <EmptyActions data={data} copy={c} />
      ) : (
        <div className="flex flex-col gap-4">
          {groupByTier(shown).map(([tier, items]) => (
            <div key={tier} className="flex flex-col">
              <h3 className="pb-1 font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
                {c.tier(tier)}
              </h3>
              <ul className={ACTION_LIST}>
                {items.map((action) => (
                  <ActionRow
                    key={action.id}
                    action={action}
                    onOpen={() => setOpened(action)}
                    onPrompt={loadPrompt ? () => openActionPrompt(action, loadPrompt) : undefined}
                    onAnswer={onSetState ? (state, message) => answer(action, state, message) : undefined}
                    copy={c}
                  />
                ))}
              </ul>
            </div>
          ))}
        </div>
      )}

      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-[var(--color-text-tertiary)]">
        {rows.length > preview && (
          <button
            type="button"
            onClick={() => setExpanded((e) => !e)}
            className={`rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] ${ACTION_LINK}`}
          >
            {expanded ? c.showFewer : c.showAll(Math.min(rows.length, total))}
          </button>
        )}
        {total > rows.length && (
          <span className="tabular-nums">
            {c.listing(rows.length, total)}
          </span>
        )}
        {h.hidden + (h.actions.length - rows.length) > 0 && (
          <span className="tabular-nums">
            {c.answered(h.hidden + (h.actions.length - rows.length))}
          </span>
        )}
        {unavailable.length > 0 && (
          <span>
            {c.notChecked(unavailable.join(", ").replace(/_/g, " "))}
            {unavailableHint === undefined ? (
              <>
                {" Run "}
                <code className="font-mono text-[0.85em]">repowise update</code>
                {" to include them."}
              </>
            ) : unavailableHint === null ? null : (
              <> {unavailableHint}</>
            )}
          </span>
        )}
      </div>

      <ActionDrawer
        action={opened}
        onClose={() => setOpened(null)}
        evidenceHref={opened ? hrefFor(opened) : null}
        fileHref={fileHref}
        onAnswer={
          onSetState && opened
            ? (state, message) => answer(opened, state, message)
            : undefined
        }
        loadPrompt={loadPrompt}
        showCliCommands={showCliCommands}
        LinkComponent={LinkComponent}
        renderTitle={withInlineCode}
      />
      {promptModal}
    </OverviewSection>
  );
}

/**
 * `path:line` for an action whose title does not already name its file, so a
 * row like a Fix-first item ("Extract lines 60-122 of quick_repo_scan") says
 * where without opening it. The line is the first piece of evidence in that
 * file; titles that carry the path in backticks keep their own.
 */
export function actionLocation(action: NextAction): string | null {
  const { kind, path } = action.target;
  if ((kind !== "file" && kind !== "symbol") || !path) return null;
  if (action.title.includes(path)) return null;
  const line = action.details.find((d) => d.path === path && d.line)?.line;
  return line ? `${path}:${line}` : path;
}

/** One heading per tier in core's order, rank order kept inside each, as the
 *  CLI groups them. A tier this build does not know trails under its raw name
 *  rather than dropping its rows. */
export function groupByTier(actions: NextAction[]): [ActionTier, NextAction[]][] {
  const groups = new Map<ActionTier, NextAction[]>(ACTION_TIER_ORDER.map((t) => [t, []]));
  for (const a of actions) {
    const group = groups.get(a.tier);
    if (group) group.push(a);
    else groups.set(a.tier, [a]);
  }
  return [...groups].filter(([, items]) => items.length > 0);
}

/** The list "Do next" rows sit in: plain bullets, as the pages list what changed. */
export const ACTION_LIST = "m-0 ml-5 flex list-disc flex-col gap-1 p-0 text-[var(--color-text-secondary)]";

const FOCUS =
  "rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";

interface ActionItemProps {
  title: string;
  impact: string;
  /** Before the title, for work that cannot wait. */
  mark?: ReactNode;
  /** The repositories it belongs to, where the list covers more than one. */
  owner?: ReactNode;
  path?: string | null | undefined;
  effort?: ReactNode;
  /** The page that holds the evidence. */
  detailsHref?: string | null | undefined;
  /** Opens the full details in place, where the host has them. */
  onDetails?: (() => void) | undefined;
  /** Open the agent prompt. Omit to hide it. */
  onPrompt?: (() => void) | undefined;
  menu?: ReactNode;
  LinkComponent?: ElementType | undefined;
  copy: NextActionsCopy;
}

/**
 * One thing to do, as a line in an `ACTION_LIST`. The line says what; why it
 * is listed, where it is, the agent prompt and the way in open on it.
 */
export function ActionItem(props: ActionItemProps) {
  const { title, impact, mark, owner, path, effort } = props;
  const [open, setOpen] = useState(false);
  const detailId = useId();
  return (
    <li className="text-sm leading-relaxed [overflow-wrap:anywhere]">
      {mark ? <span className="mr-2">{mark}</span> : null}
      <button
        type="button"
        aria-expanded={open}
        aria-controls={detailId}
        onClick={() => setOpen((v) => !v)}
        // Top, not baseline: on a wrapped title the bullet stays on its first line.
        className={`mr-2 cursor-pointer text-left align-top hover:text-[var(--color-text-primary)] ${FOCUS}`}
      >
        {withInlineCode(title)}
        <ChevronRight
          aria-hidden
          className={`ml-1 inline size-3 text-[var(--color-text-tertiary)] transition-transform motion-reduce:transition-none ${open ? "rotate-90" : ""}`}
        />
      </button>
      {owner ? <span className="text-xs text-[var(--color-text-tertiary)]">{owner}</span> : null}
      <div id={detailId} hidden={!open} className="max-w-[80ch] pb-2 text-xs leading-relaxed">
        {open && (
          <>
            <p className="m-0 [text-wrap:pretty]">{withInlineCode(impact)}</p>
            <ActionPlace path={path} effort={effort} />
            <ActionControls {...props} />
          </>
        )}
      </div>
    </li>
  );
}

function ActionPlace({ path, effort }: Pick<ActionItemProps, "path" | "effort">) {
  if (!path && !effort) return null;
  return (
    <p className="m-0 text-[var(--color-text-tertiary)]">
      {path ? (
        <span className="font-mono">
          <SlashBreaks text={path} />
        </span>
      ) : null}
      {path && effort ? " · " : null}
      {effort}
    </p>
  );
}

function ActionControls({ title, detailsHref, onDetails, onPrompt, menu, LinkComponent, copy }: ActionItemProps) {
  if (!onPrompt && !onDetails && !detailsHref && !menu) return null;
  const Link = LinkComponent ?? "a";
  const plainTitle = title.replace(/`/g, "");
  const details = {
    className: `text-xs ${FOCUS} ${ACTION_LINK}`,
    "aria-label": `${copy.openDetails}: ${plainTitle}`,
  };
  return (
    <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5 print:hidden">
      {onPrompt ? (
        <AiPromptButton
          label={AGENT_PROMPT_LABEL}
          ariaLabel={`${AGENT_PROMPT_LABEL}: ${plainTitle}`}
          onClick={onPrompt}
        />
      ) : null}
      {onDetails ? (
        <button type="button" onClick={onDetails} {...details}>
          {copy.openDetails}
        </button>
      ) : detailsHref ? (
        <Link href={detailsHref} {...details}>
          {copy.openDetails}
        </Link>
      ) : null}
      {menu}
    </div>
  );
}

/** The severity before the title, only for work that cannot wait. */
export function ActionMark({ action, copy }: { action: NextAction; copy: NextActionsCopy }) {
  if (action.tier !== "act_now") return null;
  return (
    <SeverityMark
      severity={action.severity}
      label={copy.severity(action.severity)}
      className="translate-y-[-1px]"
    />
  );
}

/** "Medium effort, worth a check". */
export function actionEffort(action: NextAction, copy: NextActionsCopy): string {
  const effort = copy.effort(action.effort);
  return action.confidence === "medium" ? `${effort}, ${copy.worthCheck}` : effort;
}

function ActionRow({
  action,
  onOpen,
  onPrompt,
  onAnswer,
  copy: c,
}: {
  action: NextAction;
  /** Open the action's drawer. */
  onOpen: () => void;
  onPrompt?: (() => void) | undefined;
  onAnswer?: ((state: ActionStateValue, message: string) => void) | undefined;
  copy: NextActionsCopy;
}) {
  return (
    <ActionItem
      title={action.title}
      impact={action.impact}
      mark={action.tier === "act_now" ? <ActionMark action={action} copy={c} /> : null}
      path={actionLocation(action)}
      effort={actionEffort(action, c)}
      onDetails={onOpen}
      onPrompt={onPrompt}
      menu={
        onAnswer ? (
          <RowOverflow
            label={c.moreFor(action.title.replace(/`/g, ""))}
            items={[
              { label: c.markDone, icon: Check, onSelect: () => onAnswer("done", c.markedDone) },
              { label: c.snooze, icon: BellOff, onSelect: () => onAnswer("snoozed", c.snoozed) },
              { label: c.dismiss, icon: X, onSelect: () => onAnswer("dismissed", c.dismissed) },
            ]}
          />
        ) : null
      }
      copy={c}
    />
  );
}

function EmptyActions({ data, copy }: { data: ActionsResponse; copy: NextActionsCopy }) {
  const checked = data.rules.filter((r) => r.status === "evaluated").length;
  const skipped = data.rules.filter((r) => r.status === "not_applicable");
  return (
    <div className="flex flex-col gap-1 py-2 text-sm text-[var(--color-text-secondary)]">
      <p>{copy.emptyChecks(checked)}</p>
      {skipped.length > 0 && (
        <p className="text-xs text-[var(--color-text-tertiary)]">
          {skipped.map((r) => r.reason).join(" ")}
        </p>
      )}
    </div>
  );
}
