"use client";

import { useState } from "react";
import { Check, Copy } from "lucide-react";

/** A shell command with a copy button; when the clipboard is blocked it stays selectable. */
export interface CommandLineLabels {
  copied: string;
  copyCommand: string;
  copy: string;
}

export const DEFAULT_COMMAND_LINE_LABELS: CommandLineLabels = {
  copied: "Copied",
  copyCommand: "Copy command",
  copy: "Copy",
};

export function CommandLine({
  command,
  labels,
}: {
  command: string;
  labels?: Partial<CommandLineLabels> | undefined;
}) {
  const l = { ...DEFAULT_COMMAND_LINE_LABELS, ...labels };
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
    <div className="mt-2 flex min-w-0 items-start gap-2 rounded bg-[var(--color-bg-inset)] px-2.5 py-1.5">
      <code className="min-w-0 flex-1 font-mono text-xs text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
        {command}
      </code>
      <button
        type="button"
        onClick={() => void copy()}
        aria-label={copied ? l.copied : l.copyCommand}
        className="inline-flex shrink-0 items-center gap-1 rounded text-xs text-[var(--color-text-tertiary)] hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
      >
        {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
        <span aria-hidden>{copied ? l.copied : l.copy}</span>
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
  /** The copy button's names, when the host has them. */
  copy?: Partial<CommandLineLabels>;
}

/**
 * Commands with a placeholder, behind "Show command": a step never leads with
 * a command that runs wrong as printed, and the note says who fills it in.
 */
export function FillCommand({ commands, labels }: { commands: readonly string[]; labels: FillCommandLabels }) {
  const [open, setOpen] = useState(false);
  if (commands.length === 0) return null;
  return (
    <div className="mt-2">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="rounded text-xs text-[var(--color-text-secondary)] underline decoration-[var(--color-border-default)] underline-offset-2 hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
      >
        {open ? labels.hide : labels.show}
      </button>
      {open && (
        <div>
          {labels.note && (
            <p className="mt-1.5 text-xs leading-relaxed text-[var(--color-text-tertiary)] [text-wrap:pretty]">
              {labels.note}
            </p>
          )}
          {commands.map((command) => (
            <CommandLine key={command} command={command} labels={labels.copy} />
          ))}
        </div>
      )}
    </div>
  );
}
