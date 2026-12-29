"use client";

/**
 * The page's actions: the two prompts, copied on click and shown under the
 * buttons, and everything else behind More.
 */

import { useRef, useState, type ReactNode } from "react";
import { Check, Copy } from "lucide-react";
import { cn } from "../lib/cn";
import { writeClipboard } from "../health/ai-prompt-button";
import { Button } from "../ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "../ui/popover";
import { FOCUS } from "./review-parts";
import type { HealthCheckState } from "./health-check-panel";
import { COPY_WORDS, PROMPT_TITLE, PromptPanel, type CopyState, type PromptKind } from "./prompt-panel";
import { count } from "./review-status";
import { closestRun, type ReviewTests } from "./review-tests";

const SIZE = "h-[34px] gap-2 rounded-lg px-3.5 text-xs [&_svg]:size-3.5 max-sm:h-10";
const FLASH_MS = 1400;

interface OpenPrompt {
  kind: PromptKind;
  copied: "copied" | "refused" | null;
  /** The text that was copied: once the prompt changes, "Copied" is no longer true. */
  text: string | null;
}

/** What is open and how its last copy went; the text itself is always the current one. */
export function useReviewPrompts(textOf: (kind: PromptKind) => string | null) {
  const [open, setOpen] = useState<OpenPrompt | null>(null);
  const buttons = useRef<Partial<Record<PromptKind, HTMLButtonElement | null>>>({});
  const [flash, setFlash] = useState<PromptKind | null>(null);
  const text = open ? textOf(open.kind) : null;
  const state: CopyState = text === null ? "waiting" : (open?.text === text && open?.copied) || "ready";
  const copy = async (kind: PromptKind): Promise<boolean> => {
    const now = textOf(kind);
    if (now === null) {
      setOpen({ kind, copied: null, text: null });
      return false;
    }
    const ok = await writeClipboard(now);
    setOpen({ kind, copied: ok ? "copied" : "refused", text: now });
    if (ok) {
      setFlash(kind);
      window.setTimeout(() => setFlash(null), FLASH_MS);
    }
    return ok;
  };
  const close = () => {
    if (open) buttons.current[open.kind]?.focus();
    setOpen(null);
  };
  const panel = (
    <>
      <p role="status" className="sr-only">
        {open ? COPY_WORDS[state] : ""}
      </p>
      {open && <PromptPanel kind={open.kind} text={text} state={state} onCopy={() => copy(open.kind)} onClose={close} />}
    </>
  );
  const button = (kind: PromptKind) => (
    <Button
      key={kind}
      ref={(el) => {
        buttons.current[kind] = el;
      }}
      type="button"
      variant={kind === "review" ? "default" : "outline"}
      className={cn(SIZE, "max-sm:flex-1")}
      onClick={() => void copy(kind)}
    >
      {flash === kind ? <Check aria-hidden /> : <Copy aria-hidden />}
      {flash === kind ? "Copied" : `Copy ${PROMPT_TITLE[kind].toLowerCase()}`}
    </Button>
  );
  return { buttons: [button("review"), button("test")], panel };
}

const ITEM = cn("block w-full px-2.5 py-2 text-left text-xs text-[var(--color-text-primary)] hover:bg-[var(--color-bg-selected,var(--color-bg-elevated))]", FOCUS, "rounded-md");

function ItemText({ label, note }: { label: string; note: string }) {
  return (
    <>
      {label}
      <span className="block text-[var(--color-text-tertiary)]">{note}</span>
    </>
  );
}

/** The command to copy: the closest tests first, else the whole list's. */
function commandOf(t: ReviewTests | null): { text: string; note: string } | null {
  if (!t) return null;
  const { commands } = t.closest;
  if (commands.length > 0)
    return { text: commands.join("\n"), note: `Runs ${closestRun(t.closest)}` };
  const own = t.commands.length > 0;
  const whole = own ? t.commands : t.closest.packages;
  if (whole.length === 0) return null;
  return { text: whole.join("\n"), note: !own || t.packages.length > 0 ? "Runs whole packages" : `Runs ${count(t.commanded, t.unit)}` };
}

function CopyCommand({ command, onDone }: { command: { text: string; note: string }; onDone: () => void }) {
  const [note, setNote] = useState(command.note);
  const copy = async () => {
    const ok = await writeClipboard(command.text);
    setNote(ok ? "Copied" : "Copying was refused. It is under Show tests.");
    if (ok) window.setTimeout(onDone, FLASH_MS);
  };
  return (
    <button type="button" className={ITEM} onClick={() => void copy()}>
      <ItemText label="Copy test command" note={note} />
      <span role="status" className="sr-only">
        {note === command.note ? "" : note}
      </span>
    </button>
  );
}

const CHECK_NOTE = "Compares code health before and after this change";

/** The actions few readers need each time. Nothing renders when the host offers none of them. */
export function MoreActions({
  tests,
  check,
  markdownHref,
}: {
  tests: ReviewTests | null;
  check: { state: HealthCheckState | undefined; onRun: () => void } | undefined;
  markdownHref: string | undefined;
}) {
  const [open, setOpen] = useState(false);
  const command = commandOf(tests);
  const close = () => setOpen(false);
  const items: ReactNode[] = [];
  if (command) items.push(<CopyCommand key="command" command={command} onDone={close} />);
  if (check) {
    const running = check.state?.status === "running";
    items.push(
      <button
        key="health"
        type="button"
        className={cn(ITEM, "disabled:opacity-60")}
        disabled={running}
        onClick={() => {
          check.onRun();
          close();
        }}
      >
        <ItemText label={running ? "Checking health..." : check.state ? "Run health check again" : "Run health check"} note={CHECK_NOTE} />
      </button>,
    );
  }
  if (markdownHref)
    items.push(
      <a key="markdown" href={markdownHref} target="_blank" rel="noreferrer" className={ITEM} onClick={close}>
        <ItemText label="Markdown for agents" note="This review as plain text, on its own page" />
      </a>,
    );
  if (items.length === 0) return null;
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button type="button" variant="ghost" className={cn(SIZE, "px-2.5 hover:bg-transparent")}>
          More
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" aria-label="More actions" className="w-[270px] max-w-[calc(100vw-2rem)] rounded-[10px] p-1.5">
        {items}
      </PopoverContent>
    </Popover>
  );
}
