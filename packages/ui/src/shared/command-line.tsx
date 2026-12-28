"use client";

import { useState, type ReactNode } from "react";
import { Check, Copy } from "lucide-react";
import { cn } from "../lib/cn";
import { ACTION_LINK } from "./link-styles";

/**
 * A shell command with a copy button; when the clipboard is blocked it stays
 * selectable. `plain` drops the ground, for a command inside a list row.
 */
export function CommandLine({ command, plain = false }: { command: string; plain?: boolean }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(command);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      /* clipboard blocked: the command stays selectable */
    }
  };
  return (
    <div
      className={cn(
        "flex min-w-0 items-start",
        plain ? "mt-1 gap-3" : "mt-2 gap-2 rounded bg-[var(--color-bg-inset)] px-2.5 py-1.5",
      )}
    >
      <code className={cn("min-w-0 font-mono text-xs text-[var(--color-text-primary)] [overflow-wrap:anywhere]", !plain && "flex-1")}>
        {command}
      </code>
      <button
        type="button"
        onClick={() => void copy()}
        aria-label={copied ? "Copied" : "Copy command"}
        className="inline-flex shrink-0 items-center gap-1 rounded text-xs text-[var(--color-text-tertiary)] hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
      >
        {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
        <span aria-hidden>{copied ? "Copied" : "Copy"}</span>
      </button>
    </div>
  );
}

/** A placeholder such as `<value>` or `<args>`: the person fills it in. */
const PLACEHOLDER = /<[a-z][a-z0-9_-]*>/i;

/** Whether `command` carries a placeholder, so it cannot be copied and run as is. */
export function hasPlaceholder(command: string): boolean {
  return PLACEHOLDER.test(command);
}

export interface FillCommandLabels {
  show: string;
  hide: string;
  /** Says the person fills the placeholder in; shown above the commands. */
  note?: string | undefined;
}

/** Commands folded under one quiet link, for a row whose main action is its prompt. */
export function CommandFold({
  labels,
  children,
}: {
  labels: Pick<FillCommandLabels, "show" | "hide">;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  return (
    <div className="mt-2">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className={`rounded text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] ${ACTION_LINK}`}
      >
        {open ? labels.hide : labels.show}
      </button>
      {open && <div>{children}</div>}
    </div>
  );
}

/**
 * Commands with a placeholder, behind "Show command": a step never leads with
 * a command that runs wrong as printed, and the note says who fills it in.
 */
export function FillCommand({ commands, labels }: { commands: readonly string[]; labels: FillCommandLabels }) {
  if (commands.length === 0) return null;
  return (
    <CommandFold labels={labels}>
      {labels.note && (
        <p className="mt-1.5 text-xs leading-relaxed text-[var(--color-text-tertiary)] [text-wrap:pretty]">
          {labels.note}
        </p>
      )}
      {commands.map((command) => (
        <CommandLine key={command} command={command} />
      ))}
    </CommandFold>
  );
}
