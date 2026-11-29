import * as React from "react";
import { formatNumber } from "../lib/format";

/** The setup layers Overview offers, in order: an agent on the index, then docs a model wrote. */
export type NextStep = "agent" | "docs";

/**
 * The one step to offer: connect an agent until one is, then write the docs
 * with a model while the index is keyless or mostly built from the index; then
 * nothing. `agentConnected` null means the host cannot tell, so that step is
 * skipped rather than offered to someone who may have done it.
 */
export function nextStep({
  agentConnected,
  docsWanted,
}: {
  agentConnected: boolean | null;
  docsWanted: boolean;
}): NextStep | null {
  if (agentConnected === false) return "agent";
  return docsWanted ? "docs" : null;
}

/** Whether the docs step applies: no model prose, or under half the pages have it. */
export function docsWanted(pages: number, prosePages: number | null | undefined): boolean {
  return pages > 0 && prosePages != null && prosePages * 2 < pages;
}

export interface NextStepCopy {
  next: string;
  stepOf: (step: number, total: number) => string;
  agentConnected: string;
  agentTitle: string;
  agentBody: string;
  agentAction: string;
  agentThen: string;
  docsTitle: string;
  docsBody: (pagesFromIndex: number) => string;
  docsAction: string;
}

export const NEXT_STEP_COPY: NextStepCopy = {
  next: "Next",
  stepOf: (step, total) => `Step ${step} of ${total}`,
  agentConnected: "Agent connected",
  agentTitle: "Connect your agent",
  agentBody:
    "Your coding agent reads this index over MCP: who calls a function, what a change risks, which decisions govern a file, before it edits.",
  agentAction: "Connect agent",
  agentThen: "Then: write the docs with a model",
  docsTitle: "Write the documentation with your model",
  docsBody: (pages) =>
    `${formatNumber(pages)} ${pages === 1 ? "page is" : "pages are"} built from the index. Your model writes the prose for the pages people and agents read most. You see the cost before anything runs.`,
  docsAction: "Write with a model",
};

export interface NextStepCardProps {
  step: NextStep | null;
  /** Whether the docs step follows the agent step, so the card can say "step 1 of 2". */
  docsNext: boolean;
  /** Whether an agent is known to be connected, so the docs step can say so. */
  agentConnected: boolean | null;
  /** Pages built from the index alone, for the docs step's sentence. */
  pagesFromIndex: number;
  /** Where the agent step's button goes: the host's agent setup page. */
  agentHref: string;
  /** Opens the host's model sheet, which shows the cost before anything runs. */
  onWriteDocs: () => void;
  LinkComponent?: React.ElementType | undefined;
  copy?: Partial<NextStepCopy> | undefined;
}

const ACTION =
  "inline-flex h-9 shrink-0 items-center rounded-lg bg-[var(--color-action-primary)] px-4 text-[13px] font-medium text-[var(--color-text-on-action)] hover:bg-[var(--color-action-primary-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";

/** "Step n of total": the docs step counts as step 2 only where the agent step is known done. */
function stepPosition(isAgent: boolean, docsNext: boolean, agentConnected: boolean | null) {
  const total = isAgent ? (docsNext ? 2 : 1) : agentConnected ? 2 : 1;
  return { number: isAgent ? 1 : total, total };
}

/**
 * One card with the next setup step, and nothing once every step is done. The
 * host decides the step ({@link nextStep}) from what it knows and wires the
 * actions; the card only lays it out.
 */
export function NextStepCard({
  step,
  docsNext,
  agentConnected,
  pagesFromIndex,
  agentHref,
  onWriteDocs,
  LinkComponent,
  copy,
}: NextStepCardProps) {
  if (!step) return null;
  const c = { ...NEXT_STEP_COPY, ...copy };
  const A = LinkComponent ?? "a";
  const isAgent = step === "agent";
  const { number, total } = stepPosition(isAgent, docsNext, agentConnected);
  return (
    <section
      aria-labelledby="next-step"
      className="flex flex-col gap-4 rounded-xl border border-[var(--color-border-default)] bg-[var(--color-bg-surface)] px-5 py-4 sm:flex-row sm:items-center sm:gap-6"
    >
      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
        <span className="flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
          <span className="text-[var(--color-accent-primary)]">● {c.next}</span>
          {total > 1 ? <span>{c.stepOf(number, total)}</span> : null}
          {!isAgent && agentConnected ? <span className="text-[var(--color-success)]">{c.agentConnected}</span> : null}
        </span>
        <h2 id="next-step" className="m-0 text-base font-semibold text-[var(--color-text-primary)]">
          {isAgent ? c.agentTitle : c.docsTitle}
        </h2>
        <p className="m-0 max-w-[72ch] text-[13px] leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
          {isAgent ? c.agentBody : c.docsBody(pagesFromIndex)}
        </p>
      </div>
      <div className="flex flex-col items-start gap-1.5 sm:items-end">
        {isAgent ? (
          <A href={agentHref} className={ACTION}>
            {c.agentAction}
          </A>
        ) : (
          <button type="button" className={ACTION} onClick={onWriteDocs}>
            {c.docsAction}
          </button>
        )}
        {isAgent && docsNext ? (
          <span className="text-xs text-[var(--color-text-tertiary)]">{c.agentThen}</span>
        ) : null}
      </div>
    </section>
  );
}
