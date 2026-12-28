"use client";

/**
 * A setup step shown on the page its payoff lands on (Tests for coverage,
 * Documentation for a model, Production for runtime evidence), fed by the
 * served setup row itself, so its words and command are the ones `repowise
 * next` and the Setup page show.
 *
 * - Partial: the page works without the step. `StepBand` is one line under
 *   the page header: the short payoff, the agent prompt, the command on
 *   request (with the step's full account). The page never repeats it.
 *   Dismissed, it folds to a small chip that brings it back.
 * - Stale: the step's own `_stale` rule is open (data measured at another
 *   commit). Same band, warning tone, and the action is the refresh.
 * - Empty: the page has nothing without the step. `StepEmpty` makes the step
 *   the body, beside what the page shows once it is done.
 *
 * Data and callbacks only (no fetching, no routing), so any host mounts it.
 */

import { useCallback, useEffect, useRef, useState, type ReactNode, type Ref } from "react";
import { EyeOff, RefreshCw, X } from "lucide-react";
import type { NextAction } from "@repowise-dev/types/generated/http";
import { cn } from "../lib/cn";
import { AiPromptButton } from "../health/ai-prompt-button";
import { CommandLine, FillCommand, hasPlaceholder } from "../shared/command-line";

export type StepState = "open" | "stale";

/** One served setup row, as a page shows it. Built with `stepsForView`. */
export interface StepRow {
  /** The setup rule (ActionRule); the anchor (`#rule`) and the dismissal key. */
  rule: string;
  /** Core's title, backticks stripped. */
  title: string;
  /** Core's full account of the step (and any cost or ask-first warning); shown with the command. */
  impact: string;
  /** Core's one short payoff line, what the band says. Falls back to the title. */
  payoff: string;
  /** What the person or their agent runs. */
  command: string | null;
  /** Core's whole ordered step list (`commands[].cli`), e.g. a plugin's
   *  install, settings, secret and first sync; empty when it serves one. */
  commands?: readonly string[];
  view: string | null;
  rung: number | null;
  /** `stale` for a `*_stale` rule (coverage_stale, runtime_stale). */
  state: StepState;
}

/** Open setup rows for one view, in served order. Pure. */
export function stepsForView(actions: readonly NextAction[] | undefined, view: string): StepRow[] {
  return (actions ?? [])
    .filter((a) => a.tier === "improve_signal" && a.view === view)
    .map((a) => ({
      rule: a.rule,
      title: a.title.replace(/`/g, ""),
      impact: a.impact,
      payoff: a.payoff ?? `${a.title.replace(/`/g, "")}.`,
      command: a.command ?? null,
      commands: (a.commands ?? []).map((c) => c.cli).filter((c): c is string => Boolean(c)),
      view: a.view ?? null,
      rung: a.rung ?? null,
      state: a.rule.endsWith("_stale") ? "stale" : "open",
    }));
}

export interface StepLabels {
  /** The one shared agent prompt label: "Copy prompt". */
  copyPrompt: string;
  copied: string;
  showCommand: string;
  hideCommand: string;
  /** Accessible name of the band's close control. */
  dismiss: string;
  /** The chip a dismissed band leaves; a click brings the band back. */
  restore: (title: string) => string;
  /** The stale band's action label, when the host can refresh it itself. */
  refresh: string;
  /** Beside a command with a placeholder such as `<value>`: the person fills it in. */
  fillNote?: string | undefined;
}

const STORAGE_PREFIX = "repowise.step.";

/**
 * Per repo, per step dismissal, kept in this browser's localStorage
 * (`repowise.step.<repoKey>.<rule>`). A band is a hint, not setup state, so
 * nothing is written to the server. Without storage a dismissal lasts until
 * the page reloads.
 */
export function useStepDismissal(
  repoKey: string,
  rule: string,
): { dismissed: boolean; dismiss(): void; restore(): void } {
  const key = `${STORAGE_PREFIX}${repoKey}.${rule}`;
  // Held with its key, so a new repo or rule never borrows the last one's answer.
  const [state, setState] = useState<{ key: string; dismissed: boolean } | null>(null);
  // Read after mount, so the server render and the first client render agree.
  useEffect(() => {
    let stored = false;
    try {
      stored = window.localStorage.getItem(key) === "1";
    } catch {
      /* storage blocked: shown */
    }
    setState({ key, dismissed: stored });
  }, [key]);
  const write = useCallback(
    (next: boolean) => {
      try {
        if (next) window.localStorage.setItem(key, "1");
        else window.localStorage.removeItem(key);
      } catch {
        /* storage blocked: this page only */
      }
      setState({ key, dismissed: next });
    },
    [key],
  );
  const dismissed = state?.key === key && state.dismissed;
  return { dismissed, dismiss: () => write(true), restore: () => write(false) };
}

const QUIET_BUTTON =
  "inline-flex h-7 shrink-0 items-center gap-1.5 rounded-md px-2 text-xs text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-action-soft-hover)] hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";

export interface StepBandProps {
  step: StepRow;
  /** Built by the host (the Setup prompt builder), the same text as the Setup row's. */
  prompt: () => string;
  labels: StepLabels;
  dismissed: boolean;
  onDismiss: () => void;
  onRestore: () => void;
  /** Stale only. Absent: the command is the refresh, shown open. */
  onRefresh?: (() => void) | undefined;
  /** Runs when the prompt is copied (a telemetry hook). */
  onCopyPrompt?: (() => void) | undefined;
  /** The host's own way to take the step in place (e.g. the page's write
   *  button), so the band and the page offer it once. */
  action?: StepAction | undefined;
  /** A quiet link at the end of the band, e.g. the page's one hosted tip folded in. */
  secondary?: StepSecondary | undefined;
  className?: string | undefined;
}

/** An in-place action the host moves into the band. */
export interface StepAction {
  label: string;
  onClick: () => void;
  disabled?: boolean | undefined;
}

/** A quiet outbound link the host folds into the band. */
export interface StepSecondary {
  label: string;
  href: string;
  /** Runs on click (the host's own tracking or dismissal). */
  onClick?: (() => void) | undefined;
}

/** Partial or stale: one line under the page header; dismissed, a small chip. */
export function StepBand({
  dismissed,
  onDismiss,
  onRestore,
  labels,
  step,
  className,
  ...rest
}: StepBandProps) {
  // After the reader hides or restores the band, focus follows to what replaced it.
  const moved = useRef(false);
  const chip = useRef<HTMLButtonElement>(null);
  const band = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!moved.current) return;
    moved.current = false;
    (dismissed ? chip.current : band.current)?.focus();
  }, [dismissed]);
  const toggle = (fn: () => void) => () => {
    moved.current = true;
    fn();
  };

  if (dismissed) {
    return (
      <div className={cn("flex justify-end", className)}>
        <button
          ref={chip}
          type="button"
          onClick={toggle(onRestore)}
          className="inline-flex items-center gap-1.5 rounded-full border border-[var(--color-border-subtle)] px-2.5 py-0.5 text-[11px] text-[var(--color-text-tertiary)] transition-colors hover:border-[var(--color-border-hover)] hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
        >
          <EyeOff aria-hidden className="h-3 w-3" />
          {labels.restore(step.title)}
        </button>
      </div>
    );
  }
  // Keyed by rule, so a step that changes in place (open to stale) starts fresh.
  return (
    <OpenBand
      key={step.rule}
      ref={band}
      step={step}
      labels={labels}
      onDismiss={toggle(onDismiss)}
      className={className}
      {...rest}
    />
  );
}

type OpenBandProps = Omit<StepBandProps, "dismissed" | "onRestore"> & {
  ref: Ref<HTMLElement>;
};

/** The band itself: one line. The dot in the payoff says that a step is stale. */
function OpenBand({
  ref,
  step,
  prompt,
  labels,
  onDismiss,
  onRefresh,
  onCopyPrompt,
  action,
  secondary,
  className,
}: OpenBandProps) {
  const stale = step.state === "stale";
  const [showCommand, setShowCommand] = useState(false);
  return (
    <section
      ref={ref}
      tabIndex={-1}
      aria-label={step.title}
      data-state={step.state}
      className={cn(
        "border-l-2 border-[var(--color-border-default)] py-1.5 pl-3 focus:outline-none",
        className,
      )}
    >
      {/* The close control keeps the first row's right edge; payoff and
          actions wrap beside it in a narrow column. */}
      <div className="flex items-start gap-2">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1.5">
          <StepPayoff step={step} />
          <div className="flex min-w-0 flex-wrap items-center gap-1">
            {stale && onRefresh && (
              <button type="button" onClick={onRefresh} className={QUIET_BUTTON}>
                <RefreshCw aria-hidden className="h-3.5 w-3.5" />
                {labels.refresh}
              </button>
            )}
            <AiPromptButton
              copyText={prompt}
              {...(onCopyPrompt ? { onClick: onCopyPrompt } : {})}
              label={labels.copyPrompt}
              copiedLabel={labels.copied}
            />
            {step.command && (
              <button
                type="button"
                onClick={() => setShowCommand((v) => !v)}
                aria-expanded={showCommand}
                className={QUIET_BUTTON}
              >
                {showCommand ? labels.hideCommand : labels.showCommand}
              </button>
            )}
            {/* Old data has one thing to do; the hosted tip waits for an open step. */}
            <BandExtras action={action} secondary={stale ? undefined : secondary} />
          </div>
        </div>
        <button
          type="button"
          onClick={onDismiss}
          aria-label={labels.dismiss}
          className="mt-1 shrink-0 rounded p-1 text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
        >
          <X aria-hidden className="h-3.5 w-3.5" />
        </button>
      </div>
      {showCommand && step.command && (
        <div className="mt-1 max-w-2xl">
          <p className="text-xs leading-relaxed text-[var(--color-text-tertiary)] [text-wrap:pretty]">
            {step.impact}
          </p>
          {labels.fillNote && hasPlaceholder(step.command) && (
            <p className="mt-1 text-xs leading-relaxed text-[var(--color-text-tertiary)]">{labels.fillNote}</p>
          )}
          <CommandLine command={step.command} />
        </div>
      )}
    </section>
  );
}

/** The host's in-place action and quiet outbound link, when it passes them. */
function BandExtras({ action, secondary }: { action?: StepAction | undefined; secondary?: StepSecondary | undefined }) {
  return (
    <>
      {action && (
        <button
          type="button"
          onClick={action.onClick}
          disabled={action.disabled}
          className={cn(QUIET_BUTTON, "disabled:opacity-60")}
        >
          {action.label}
        </button>
      )}
      {secondary && <SecondaryLink link={secondary} />}
    </>
  );
}

/** The host's quiet outbound link at the end of the band. */
function SecondaryLink({ link }: { link: StepSecondary }) {
  return (
    <a
      href={link.href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={link.onClick}
      className="px-2 text-xs text-[var(--color-text-tertiary)] underline-offset-2 transition-colors hover:text-[var(--color-text-primary)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
    >
      {link.label}
    </a>
  );
}

/** The step's one short payoff line; a stale step leads with a warning dot. */
function StepPayoff({ step }: { step: StepRow }) {
  return (
    <p className="min-w-0 flex-1 basis-56 text-[13px] leading-relaxed text-[var(--color-text-primary)] [text-wrap:pretty]">
      {step.state === "stale" && (
        <span
          aria-hidden
          className="mr-2 inline-block h-1.5 w-1.5 -translate-y-px rounded-full bg-[var(--color-warning)] align-middle"
        />
      )}
      {step.payoff}
    </p>
  );
}

export interface StepEmptyLabels extends StepLabels {
  /** Over the left column: what the page shows once the step is done. */
  previewHeading: string;
  /** Over the right column: the step. */
  stepHeading: string;
  /** Leads the verify line, e.g. "Check with". */
  verify?: string | undefined;
}

export interface StepEmptyProps {
  step: StepRow;
  prompt: () => string;
  labels: StepEmptyLabels;
  /** What this page shows once connected; a real preview from this repo where possible. */
  preview: ReactNode;
  /** How the person checks the step worked, e.g. `repowise status`. */
  verifyCommand?: string | null | undefined;
  /** A mark beside the step's title, e.g. the plugin's `PluginMark`. */
  mark?: ReactNode;
  /** Why this repository is offered the step, e.g. "Found sentry-sdk in pyproject.toml." */
  reason?: string | null | undefined;
  /** Further steps that each fill the page on their own (one per suggested
   *  plugin, say), listed under the first, each with its own prompt. */
  more?: readonly StepItem[] | undefined;
  /** A quiet line under the steps, e.g. the page's one hosted tip. */
  footer?: ReactNode;
  onCopyPrompt?: (() => void) | undefined;
  className?: string | undefined;
}

/** One step in the empty state's step column. */
export interface StepItem {
  step: StepRow;
  prompt: () => string;
  verifyCommand?: string | null | undefined;
  mark?: ReactNode;
  reason?: string | null | undefined;
}

const MICRO_LABEL =
  "font-mono text-[11px] uppercase tracking-wider text-[var(--color-text-tertiary)]";

/**
 * Empty: the body is the step. Left, what the page shows once connected;
 * right, the step, or several steps one under another on hairlines.
 */
export function StepEmpty({
  step,
  prompt,
  labels,
  preview,
  verifyCommand,
  mark,
  reason,
  more = [],
  footer,
  onCopyPrompt,
  className,
}: StepEmptyProps) {
  const items: StepItem[] = [{ step, prompt, verifyCommand, mark, reason }, ...more];
  return (
    <section
      aria-label={more.length > 0 ? labels.stepHeading : step.title}
      data-state={step.state}
      className={cn("grid gap-8 md:grid-cols-2 md:gap-0", className)}
    >
      <div className="min-w-0 md:pr-8">
        <h2 className={MICRO_LABEL}>{labels.previewHeading}</h2>
        <div className="mt-3">{preview}</div>
      </div>
      <div className="min-w-0 border-t border-[var(--color-border-subtle)] pt-6 md:border-l md:border-t-0 md:pl-8 md:pt-0">
        <h2 className={MICRO_LABEL}>{labels.stepHeading}</h2>
        <ul className="mt-3 divide-y divide-[var(--color-border-subtle)]">
          {items.map((item) => (
            <li key={`${item.step.rule}:${item.step.title}`} className="py-4 first:pt-0 last:pb-0">
              <StepCard
                item={item}
                labels={labels}
                named={items.length > 1}
                onCopyPrompt={onCopyPrompt}
              />
            </li>
          ))}
        </ul>
        {footer ? <div className="mt-5">{footer}</div> : null}
      </div>
    </section>
  );
}

/**
 * The step's command; one with a placeholder waits behind "Show command", so
 * the card leads with the prompt and never with a command that runs wrong as
 * printed.
 */
function StepCommand({ command, labels }: { command: string; labels: StepLabels }) {
  if (!hasPlaceholder(command)) return <CommandLine command={command} />;
  return (
    <FillCommand
      commands={[command]}
      labels={{ show: labels.showCommand, hide: labels.hideCommand, note: labels.fillNote }}
    />
  );
}

/**
 * One step: title (with its mark), its payoff and why it is offered, the
 * agent prompt, the command, the verify line. The full account rides in the
 * prompt.
 */
function StepCard({
  item: { step, prompt, verifyCommand, mark, reason },
  labels,
  named,
  onCopyPrompt,
}: {
  item: StepItem;
  labels: StepEmptyLabels;
  /** Several cards: each prompt button names its step, so the names differ. */
  named: boolean;
  onCopyPrompt?: (() => void) | undefined;
}) {
  return (
    <div className={mark ? "flex items-start gap-3" : undefined}>
      {mark ? <div className="shrink-0">{mark}</div> : null}
      <div className="min-w-0 flex-1">
        <p className="text-sm font-medium text-[var(--color-text-primary)]">{step.title}</p>
        <p className="mt-1 text-[13px] leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
          {step.payoff}
        </p>
        {reason ? (
          <p className="mt-1 text-xs text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">{reason}</p>
        ) : null}
        <div className="mt-4">
          <AiPromptButton
            copyText={prompt}
            {...(onCopyPrompt ? { onClick: onCopyPrompt } : {})}
            label={labels.copyPrompt}
            copiedLabel={labels.copied}
            {...(named ? { ariaLabel: `${labels.copyPrompt}: ${step.title}` } : {})}
          />
        </div>
        {step.command && <StepCommand command={step.command} labels={labels} />}
        {verifyCommand && labels.verify && (
          <p className="mt-3 text-xs text-[var(--color-text-tertiary)]">
            {labels.verify}{" "}
            <code className="font-mono text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
              {verifyCommand}
            </code>
          </p>
        )}
      </div>
    </div>
  );
}
