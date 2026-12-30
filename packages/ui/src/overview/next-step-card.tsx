import * as React from "react";
import { AiPromptButton } from "../health/ai-prompt-button";
import { ACTION_LINK } from "../shared/link-styles";

/** The essential setup steps Overview offers, in the ladder's order: an agent on the index, then sync. */
export type NextStep = "agent" | "sync";

/**
 * The one step to offer, from the host's setup ladder: the agent until that
 * rung is done, then sync while the post-commit hook is off; then nothing.
 * `agentConnected` null means the host cannot tell, so that step is skipped
 * rather than offered to someone who may have done it.
 */
export function nextStep({
  agentConnected,
  syncOpen,
}: {
  agentConnected: boolean | null;
  syncOpen: boolean;
}): NextStep | null {
  if (agentConnected === false) return "agent";
  return syncOpen ? "sync" : null;
}

export interface NextStepCopy {
  next: string;
  stepOf: (step: number, total: number) => string;
  /** The host's setup count, in place of "Step n of total" when it passes one. */
  progress: (done: number, total: number) => string;
  agentTitle: string;
  agentBody: string;
  agentAction: string;
  /** An agent is connected and has not called yet: restart it, then ask. */
  agentWaitingTitle: string;
  agentWaitingBody: string;
  agentWaitingAction: string;
  /** Under the agent step while sync is open too. */
  agentThen: string;
  /** The agent step's copy button, when the host passes its prompt. */
  copyPrompt?: string;
  copied?: string;
  copyFailed?: string;
  syncTitle: string;
  syncBody: string;
  syncAction: string;
}

export const NEXT_STEP_COPY: Required<NextStepCopy> = {
  next: "Next",
  stepOf: (step, total) => `Step ${step} of ${total}`,
  progress: (done, total) => `${done} of ${total} setup steps done`,
  agentTitle: "Connect your agent",
  agentBody:
    "Your coding agent reads this index over MCP: who calls a function, what a change risks, which decisions govern a file, before it edits.",
  agentAction: "Connect agent",
  agentWaitingTitle: "Ask your agent about this repo",
  agentWaitingBody:
    "Your agent is connected and has not called this index yet. Restart it to load the repowise tools, then ask it about this repo.",
  agentWaitingAction: "Agent setup",
  agentThen: "Then: turn on sync",
  copyPrompt: "Copy prompt",
  copied: "Copied",
  copyFailed: "Couldn't copy",
  syncTitle: "Turn on automatic sync",
  syncBody:
    "Automatic sync is off, so the index only moves when you sync by hand. The sync hook updates it, these figures and the last 7 days after every commit.",
  syncAction: "Turn on sync",
};

export interface NextStepCardProps {
  step: NextStep | null;
  /** An agent is connected but has not called yet: the agent step asks for a
   *  restart and a question instead of a connection. */
  agentWaiting?: boolean | undefined;
  /** Sync is open too, so the agent step is "step 1 of 2". */
  syncOpen: boolean;
  /** Whether the agent step is known done, so the sync step can be "step 2 of 2". */
  agentConnected: boolean | null;
  /** The host's agent setup (Setup's agent row). */
  agentHref: string;
  /** The prompt that takes the agent step. With it the step's action is to copy
   *  the prompt, and `agentHref` becomes a quiet link beside it. */
  agentPrompt?: (() => string) | undefined;
  /** The host's sync setup (Setup's sync row). */
  syncHref: string;
  /**
   * The host's one setup count (e.g. ladder rungs done of rungs), shown in
   * place of the card's own "Step n of total" so every surface counts alike.
   */
  progress?: { done: number; total: number } | undefined;
  LinkComponent?: React.ElementType | undefined;
  copy?: Partial<NextStepCopy> | undefined;
}

const ACTION =
  "inline-flex h-8 shrink-0 items-center self-start rounded-md bg-[var(--color-action-primary)] px-3.5 text-xs font-medium text-[var(--color-text-on-action)] hover:bg-[var(--color-action-primary-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] sm:self-auto";

/** "Step n of total" across the two essentials. */
function stepPosition(isAgent: boolean, syncOpen: boolean, agentConnected: boolean | null) {
  const total = isAgent ? (syncOpen ? 2 : 1) : agentConnected ? 2 : 1;
  return { number: isAgent ? 1 : total, total };
}

/**
 * One compact card with the next essential setup step, and nothing once both
 * are done. Essentials only (agent, then sync): optional steps such as a
 * coverage report or model-written docs sit on the figure they would fill,
 * and the Setup page keeps the full list. The host decides the step
 * ({@link nextStep}) from its setup ladder; the card only lays it out.
 */
export function NextStepCard({
  step,
  agentWaiting = false,
  syncOpen,
  agentConnected,
  agentHref,
  agentPrompt,
  syncHref,
  progress,
  LinkComponent,
  copy,
}: NextStepCardProps) {
  if (!step) return null;
  const c = { ...NEXT_STEP_COPY, ...copy };
  const A = LinkComponent ?? "a";
  const isAgent = step === "agent";
  const { number, total } = stepPosition(isAgent, syncOpen, agentConnected);
  const [title, body, action, href] = isAgent
    ? agentWaiting
      ? [c.agentWaitingTitle, c.agentWaitingBody, c.agentWaitingAction, agentHref]
      : [c.agentTitle, c.agentBody, c.agentAction, agentHref]
    : [c.syncTitle, c.syncBody, c.syncAction, syncHref];
  // Compact, on a hairline with no fill: a setup step sits under the
  // snapshot without competing with it, and leaves once it is done.
  return (
    <section
      aria-labelledby="next-step"
      className="flex flex-col gap-3 rounded-lg border border-[var(--color-border-default)] px-4 py-3 sm:flex-row sm:items-center sm:gap-5"
    >
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <span className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
          <span className="flex gap-2 font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
            <span>{c.next}</span>
            {progress ? (
              <span>{c.progress(progress.done, progress.total)}</span>
            ) : total > 1 ? (
              <span>{c.stepOf(number, total)}</span>
            ) : null}
          </span>
          <h2 id="next-step" className="m-0 text-[15px] font-semibold text-[var(--color-text-primary)]">
            {title}
          </h2>
        </span>
        <p className="m-0 max-w-[72ch] text-xs leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
          {body}
          {isAgent && syncOpen ? (
            <>
              {" "}
              <span className="text-[var(--color-text-tertiary)]">{c.agentThen}</span>
            </>
          ) : null}
        </p>
      </div>
      {isAgent && agentPrompt ? (
        <div className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-2">
          <A href={href} className={`text-xs ${ACTION_LINK}`}>
            {action}
          </A>
          <AiPromptButton
            className="order-first sm:order-none"
            copyText={agentPrompt}
            label={c.copyPrompt}
            copiedLabel={c.copied}
            failedLabel={c.copyFailed}
          />
        </div>
      ) : (
        <A href={href} className={ACTION}>
          {action}
        </A>
      )}
    </section>
  );
}
