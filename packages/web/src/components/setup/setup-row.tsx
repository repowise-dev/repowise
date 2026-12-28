"use client";

import { useEffect, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { AiPromptButton } from "@repowise-dev/ui/health/ai-prompt-button";
import { buildSetupAiPrompt } from "@repowise-dev/ui/health/ai-prompt-builder";
import { CommandFold, CommandLine } from "@repowise-dev/ui/shared/command-line";
import { withInlineCode } from "@repowise-dev/ui/shared/inline-code";
import { PluginMark } from "@repowise-dev/ui/shared/plugin-mark";
import { ACTION_LINK } from "@repowise-dev/ui/shared/link-styles";
import { cn } from "@/lib/utils/cn";
import type { SetupMsg, SetupRow, SetupTone } from "./setup-rows";

/** Only a step that needs a look gets a dot; the rest say their state in words. */
const DOT: Partial<Record<SetupTone, string>> = {
  waiting: "bg-[var(--color-warning)]",
  attention: "bg-[var(--color-warning)]",
  failed: "bg-[var(--color-error)]",
};

/** Hidden until the row is hovered or focused; always shown where there is no hover. */
const REVEAL =
  "opacity-0 focus-visible:opacity-100 group-hover/row:opacity-100 group-focus-within/row:opacity-100 [@media(hover:none)]:opacity-100";

/** A Setup row's own action (connect, change the model), as a plain link. */
export const SETUP_ACTION = cn(
  "whitespace-nowrap rounded text-xs font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] disabled:cursor-not-allowed disabled:opacity-60",
  ACTION_LINK,
);

/** A `SetupMsg` in the reader's locale; doctor text passes through as is. */
export function useSetupText() {
  const t = useTranslations("setup.row");
  return (m: SetupMsg) => ("text" in m ? m.text : t(m.key, m.values));
}

export function StatusDot({ tone, className }: { tone: SetupTone; className?: string }) {
  if (!DOT[tone]) return null;
  return (
    <span aria-hidden className={cn("inline-block h-[7px] w-[7px] shrink-0 rounded-full", DOT[tone], className)} />
  );
}

interface Props {
  row: SetupRow;
  /** The row's own action (a link or a button), if it has one. */
  action?: ReactNode;
  /** Extra content under the detail, e.g. the skipped files. */
  children?: ReactNode;
}

/**
 * One Setup row, the same for every rung: a plugin's mark and the title, the
 * detail, then the terminal command folded away; actions sit on the right. A
 * row that needs a look says so beside its title, and the status word is
 * otherwise for screen readers. Every row's prompt is the same copy link:
 * shown on a row whose step is the prompt, revealed on hover, focus and touch
 * elsewhere, to the left of the row's own action so the right edge holds.
 */
export function SetupRowView({ row, action, children }: Props) {
  const text = useSetupText();
  const attention = row.action?.kind === "prompt";
  const title = text(row.title);
  const marked = row.tone in DOT;
  return (
    <div
      id={row.id}
      data-row={row.id}
      className="group group/row relative grid scroll-mt-24 grid-cols-[minmax(0,1fr)] border-t border-[var(--color-border-default)] py-3 sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-x-6 data-[linked=true]:bg-[var(--color-selection-wash)] motion-safe:transition-colors motion-safe:duration-700"
    >
      {/* Rule ids as extra anchors, so `#sync_hook_missing` lands here too. */}
      {row.anchors?.map((rule) => (
        <span key={rule} id={rule} aria-hidden className="absolute top-0 scroll-mt-24" />
      ))}
      <div className="min-w-0">
        <h3 className="flex flex-wrap items-center gap-x-2 text-sm font-medium text-[var(--color-text-primary)]">
          {row.mark && <PluginMark plain mark={row.mark} title={title} size={16} />}
          <span className="min-w-0 [overflow-wrap:anywhere]">{title}</span>
          <span
            className={
              marked
                ? cn(
                    "inline-flex items-center gap-1.5 text-xs font-normal text-[var(--color-text-tertiary)]",
                    row.tone === "failed" && "text-[var(--color-error)]",
                  )
                : "sr-only"
            }
          >
            <StatusDot tone={row.tone} />
            {text(row.status)}
          </span>
        </h3>
        <p className="mt-0.5 max-w-[72ch] text-xs leading-relaxed text-[var(--color-text-secondary)] [overflow-wrap:anywhere] [text-wrap:pretty]">
          {withInlineCode(text(row.detail))}
        </p>
        {row.note && (
          <p className="mt-0.5 text-xs text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">{withInlineCode(text(row.note))}</p>
        )}
        {children}
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-2 sm:row-span-2 sm:mt-0 sm:self-start">
        <SetupPrompt row={row} quiet={!attention} />
        {!attention && action}
      </div>
      <div className="min-w-0 sm:col-start-1">
        <RowCommands row={row} />
      </div>
    </div>
  );
}

const STEP_NOTE = "mt-2 text-xs leading-relaxed text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]";

/**
 * The row's command, or a plugin's steps in the order they are taken: install,
 * settings the person fills in, the secret they set in their own terminal, and
 * the first sync.
 */
function RowCommands({ row }: { row: SetupRow }) {
  const t = useTranslations("setup.step");
  const tp = useTranslations("setup.row.plugin");
  const steps = row.steps ?? [{ kind: "run" as const, command: row.command }];
  return (
    <>
      {/* The prompt leaves this step to the person, so it stays in view. */}
      {steps.map((step) =>
        step.kind === "secret" ? (
          <p key={step.command} className={STEP_NOTE}>
            {tp("secret", { key: step.key })}
          </p>
        ) : null,
      )}
      <CommandFold labels={{ show: t("showCommand"), hide: t("hideCommand") }}>
        {steps.map((step, i) => (
          <div key={step.command}>
            {step.kind === "fill" && steps[i - 1]?.kind !== "fill" && (
              <p className={STEP_NOTE}>{t("fillNote", { placeholder: "<value>" })}</p>
            )}
            <CommandLine plain command={step.command} />
          </div>
        ))}
      </CommandFold>
    </>
  );
}

/**
 * Copies the row's prompt; the link itself says "Copied". One label and one
 * weight on every Setup row; `quiet` reveals it on hover and focus.
 */
export function SetupPrompt({ row, quiet = false }: { row: SetupRow; quiet?: boolean }) {
  const t = useTranslations("setup");
  return (
    <AiPromptButton
      variant="link"
      label={t("copyPrompt")}
      copiedLabel={t("copied")}
      failedLabel={t("copyFailed")}
      ariaLabel={`${t("copyPrompt")}: ${row.prompt.title}`}
      copyText={() => (row.buildPrompt ? row.buildPrompt() : buildSetupAiPrompt(row.prompt))}
      {...(quiet ? { className: REVEAL } : {})}
    />
  );
}

/** How long a linked row stays marked after the page scrolls to it. */
const LINKED_MS = 2400;

/**
 * Scrolls to the row a `#<row id>` or `#<setup rule>` link names and marks it
 * for a moment, on load (once `ready`) and on every hash change. Rows render
 * after the setup payload loads, so the browser's own jump finds nothing.
 */
export function useLinkedRow(ready: boolean) {
  useEffect(() => {
    if (!ready) return;
    const timers: number[] = [];
    const go = () => {
      const raw = window.location.hash.slice(1);
      let id = raw;
      try {
        id = decodeURIComponent(raw);
      } catch {
        /* a malformed escape: look the fragment up as written */
      }
      if (!id) return;
      const row = document.getElementById(id)?.closest<HTMLElement>("[data-row]");
      if (!row) return;
      const still = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
      row.scrollIntoView?.({ block: "center", behavior: still ? "auto" : "smooth" });
      row.dataset.linked = "true";
      timers.push(window.setTimeout(() => delete row.dataset.linked, LINKED_MS));
    };
    go();
    window.addEventListener("hashchange", go);
    return () => {
      window.removeEventListener("hashchange", go);
      timers.forEach((t) => window.clearTimeout(t));
    };
  }, [ready]);
}
