"use client";

import { useSettingsCopy } from "@repowise-dev/ui/settings/settings-copy";

import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { AiPromptButton } from "@repowise-dev/ui/health/ai-prompt-button";
import { buildSetupAiPrompt } from "@repowise-dev/ui/health/ai-prompt-builder";
import { PluginMark } from "@repowise-dev/ui/shared/plugin-mark";
import { cn } from "@/lib/utils/cn";
import type { PluginStep, SetupMsg, SetupRow, SetupTone } from "./setup-rows";

/**
 * Status dots from the palette's fixed jobs: green done, amber attention,
 * violet model work. A step that is ready or optional is a neutral mark,
 * never a colour of its own.
 */
const DOT: Record<SetupTone, string> = {
  done: "bg-[var(--color-success)]",
  waiting: "bg-[var(--color-warning)]",
  attention: "bg-[var(--color-warning)]",
  off: "bg-[var(--color-text-tertiary)]",
  found: "bg-[var(--color-text-secondary)]",
  model: "bg-[var(--color-model)]",
};

/** Hidden until the row is hovered or focused; always shown where there is no hover. */
const REVEAL =
  "opacity-0 focus-visible:opacity-100 group-hover/row:opacity-100 group-focus-within/row:opacity-100 [@media(hover:none)]:opacity-100";

/** The same quiet underlined toggle as "Show files". */
const TOGGLE =
  "text-xs font-medium text-[var(--color-text-primary)] underline decoration-[var(--color-border-hover)] underline-offset-[3px]";

/** A `SetupMsg` in the reader's locale; doctor text passes through as is. */
export function useSetupText() {
  const t = useTranslations("setup.row");
  return (m: SetupMsg) => ("text" in m ? m.text : t(m.key, m.values));
}

export function StatusDot({ tone, className }: { tone: SetupTone; className?: string }) {
  return (
    <span aria-hidden className={cn("inline-block h-[7px] w-[7px] shrink-0 rounded-full", DOT[tone], className)} />
  );
}

/** The terminal command a row stands for, in mono. */
export function SetupCommand({ command }: { command: string }) {
  return (
    <code className="max-w-full rounded bg-[var(--color-bg-inset)] px-1.5 py-px font-mono text-[11px] text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">
      {command}
    </code>
  );
}

interface Props {
  row: SetupRow;
  /** The row's one primary action (a button or switch), if it has one. */
  action?: ReactNode;
  /** Extra content under the detail, e.g. the skipped files. */
  children?: ReactNode;
}

/**
 * One Setup row, the same for every rung: a status dot (or a plugin's mark)
 * and the title, one line of detail (the rest behind "Show details"), then
 * the terminal command; actions sit on the right. The status word is for
 * screen readers; the dot carries it on screen. Every row's prompt is the
 * same quiet copy button: shown on a row whose step is the prompt, revealed
 * on hover, focus and touch elsewhere.
 */
export function SetupRowView({ row, action, children }: Props) {
  const text = useSetupText();
  const attention = row.action?.kind === "prompt";
  const copy = useSettingsCopy();
  let title = text(row.title);
  let detail = text(row.detail);
  let note = row.note && text(row.note);
  if (row.id.startsWith("plugin-")) {
    detail = copy(`plugins.${row.id.slice(7)}`, detail);
    const found = row.note && "key" in row.note ? row.note.values?.found : null;
    const match = typeof found === "string" && /^(\S+) in (\S+)$/.exec(found);
    if (match && note) note = copy("general.detected", note, { name: match[1]!, file: match[2]! });
  } else if (row.id === "check-agent-calls") {
    title = copy("general.agentCalls", title);
    if (detail === "No agent has called this index yet. Connect one, then ask it about this repo.") {
      detail = copy("general.noCalls", detail);
    }
  } else if (row.id.startsWith("check-grammar-")) {
    title = copy("general.grammar", title, { language: title.replace(/ grammar$/, "") });
    const missing = /^not downloaded; (\d+) files would index without symbols/.exec(detail);
    if (missing) detail = copy("general.missingGrammar", detail, { count: missing[1]! });
  }
  return (
    <div
      id={row.id}
      data-row={row.id}
      className="group/row relative flex scroll-mt-24 flex-col gap-2 border-t border-[var(--color-border-default)] py-3 sm:flex-row sm:items-start sm:justify-between sm:gap-4 data-[linked=true]:bg-[var(--color-accent-muted)] motion-safe:transition-colors motion-safe:duration-700"
    >
      {/* Rule ids as extra anchors, so `#sync_hook_missing` lands here too. */}
      {row.anchors?.map((rule) => (
        <span key={rule} id={rule} aria-hidden className="absolute top-0 scroll-mt-24" />
      ))}
      <div className="min-w-0 flex-1">
        <h3 className="flex items-center gap-2 text-sm font-semibold text-[var(--color-text-primary)]">
          {row.mark ? <PluginMark mark={row.mark} title={title} size={20} className="rounded" /> : <StatusDot tone={row.tone} />}
          <span className="min-w-0">{title}</span>
          <span className="sr-only">: {text(row.status)}</span>
        </h3>
        <RowDetail detail={detail} />
        {note && (
          <p className="mt-0.5 text-xs text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">{note}</p>
        )}
        {children}
        {row.steps ? (
          <PluginSteps steps={row.steps} />
        ) : (
          <div className="mt-1.5">
            <SetupCommand command={row.command} />
          </div>
        )}
      </div>
      <div className="flex shrink-0 flex-wrap items-center gap-2">
        {!attention && action}
        <SetupPrompt row={row} quiet={!attention} />
      </div>
    </div>
  );
}

type Grouped = PluginStep | { kind: "fills"; commands: string[] };

/** Runs of settings with a placeholder, folded into one group. */
function groupFills(steps: readonly PluginStep[]): Grouped[] {
  const out: Grouped[] = [];
  for (const step of steps) {
    const last = out[out.length - 1];
    if (step.kind !== "fill") out.push(step);
    else if (last?.kind === "fills") last.commands.push(step.command);
    else out.push({ kind: "fills", commands: [step.command] });
  }
  return out;
}

/**
 * A plugin's steps in the order they are taken: install, settings, the
 * secret, the first sync. Settings with a placeholder wait behind "Show
 * command" with a note that the person fills them in, so the row never leads
 * with a command that runs wrong as printed; the prompt leads instead.
 */
function PluginSteps({ steps }: { steps: readonly PluginStep[] }) {
  return groupFills(steps).map((step) => {
    if (step.kind === "fills") return <FillLine key={step.commands.join(" ")} commands={step.commands} />;
    if (step.kind === "secret") return <SecretLine key={step.command} secret={step} />;
    return (
      <div key={step.command} className="mt-1.5">
        <SetupCommand command={step.command} />
      </div>
    );
  });
}

/** Settings the person fills in, behind a toggle, with who fills them. */
function FillLine({ commands }: { commands: string[] }) {
  const t = useTranslations("setup.step");
  const [open, setOpen] = useState(false);
  return (
    <div className="mt-1.5 flex flex-col items-start gap-1">
      <button type="button" aria-expanded={open} onClick={() => setOpen((v) => !v)} className={TOGGLE}>
        {open ? t("hideCommand") : t("showCommand")}
      </button>
      {open && (
        <>
          <p className="text-xs text-[var(--color-text-tertiary)]">{t("fillNote", { placeholder: "<value>" })}</p>
          {commands.map((command) => (
            <SetupCommand key={command} command={command} />
          ))}
        </>
      )}
    </div>
  );
}

/** A secret the person sets in their own terminal, said to be on purpose. */
function SecretLine({ secret }: { secret: { key: string; command: string } }) {
  const t = useTranslations("setup.row.plugin");
  return (
    <div className="mt-1.5 flex flex-col items-start gap-1">
      <p className="text-xs text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">{t("secret", { key: secret.key })}</p>
      <SetupCommand command={secret.command} />
    </div>
  );
}

/**
 * The detail on one line, with a toggle when it runs longer. Overflow is
 * measured, so a short line never grows a toggle it does not need.
 */
function RowDetail({ detail }: { detail: string }) {
  const t = useTranslations("setup");
  const ref = useRef<HTMLParagraphElement>(null);
  const [open, setOpen] = useState(false);
  const [overflows, setOverflows] = useState(false);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || open) return;
    const measure = () => setOverflows(el.scrollHeight > el.clientHeight + 1);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [detail, open]);

  if (!detail) return null;
  return (
    <>
      <p
        ref={ref}
        className={cn(
          "mt-0.5 text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]",
          !open && "line-clamp-1",
        )}
      >
        {detail}
      </p>
      {(overflows || open) && (
        <button type="button" aria-expanded={open} onClick={() => setOpen((v) => !v)} className={cn(TOGGLE, "mt-1")}>
          {open ? t("hideDetails") : t("showDetails")}
        </button>
      )}
    </>
  );
}

/**
 * Copies the row's prompt; the button itself says "Copied". One label and one
 * weight on every Setup row; `quiet` reveals it on hover and focus.
 */
export function SetupPrompt({ row, quiet = false }: { row: SetupRow; quiet?: boolean }) {
  const t = useTranslations("setup");
  return (
    <AiPromptButton
      variant="ghost"
      label={t("copyPrompt")}
      copiedLabel={t("copied")}
      failedLabel={t("copyFailed")}
      ariaLabel={`${t("copyPrompt")}: ${row.prompt.title}`}
      copyText={() => (row.buildPrompt ? row.buildPrompt() : buildSetupAiPrompt(row.prompt))}
      className={cn("whitespace-nowrap", quiet && REVEAL)}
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
