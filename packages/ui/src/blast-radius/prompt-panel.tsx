"use client";

import { useRef } from "react";
import { cn } from "../lib/cn";
import { ACTION, DIM, FOCUS, INK } from "./review-parts";
import { selectText } from "./tests-section";

export type PromptKind = "test" | "review";
/** `waiting`: the tests are still read, so there is no prompt yet. */
export type CopyState = "copied" | "refused" | "ready" | "waiting";

export const PROMPT_TITLE: Record<PromptKind, string> = { test: "Test prompt", review: "Review prompt" };

export const COPY_WORDS: Record<CopyState, string> = {
  copied: "Copied. Paste it into your agent.",
  refused: "Copying was refused here. Select the text below.",
  ready: "Ready to copy.",
  waiting: "Being written: the tests for this change are still read.",
};

/** The prompt a button just copied, open under the buttons so the reader sees what the agent gets. */
export function PromptPanel({
  kind,
  text,
  state,
  onCopy,
  onClose,
}: {
  kind: PromptKind;
  text: string | null;
  state: CopyState;
  onCopy: () => Promise<boolean>;
  onClose: () => void;
}) {
  const pre = useRef<HTMLPreElement>(null);
  const copy = async () => {
    if (!(await onCopy())) selectText(pre.current);
  };
  return (
    <section
      aria-label={PROMPT_TITLE[kind]}
      className="mt-5 rounded-[10px] border border-[var(--color-border-hover)] bg-[var(--color-bg-overlay)]"
    >
      <div className={cn("flex flex-wrap items-center gap-x-4 gap-y-1 px-3.5 py-2.5 text-xs", text !== null && "border-b border-[var(--color-border-default)]")}>
        <h3 className={cn("font-medium", INK)}>{PROMPT_TITLE[kind]}</h3>
        <span className={DIM}>{COPY_WORDS[state]}</span>
        <span className="ml-auto flex gap-4">
          {text !== null && (
            <button type="button" className={ACTION} onClick={() => void copy()}>
              Copy
            </button>
          )}
          <button type="button" className={ACTION} onClick={onClose}>
            Close
          </button>
        </span>
      </div>
      {text !== null && (
        <pre
          ref={pre}
          tabIndex={0}
          aria-label={`${PROMPT_TITLE[kind]} text`}
          className={cn(
            "max-h-[340px] overflow-auto whitespace-pre-wrap p-3.5 font-mono text-xs leading-[1.65] text-[var(--color-text-secondary)] [overflow-wrap:anywhere]",
            FOCUS,
          )}
        >
          {text}
        </pre>
      )}
    </section>
  );
}
