"use client";

/**
 * One decision record's verbs, shared by its row, its drawer and its page: the
 * prompt that hands it to an agent, which is the one visible action, and the
 * menu items for the rest.
 */

import * as React from "react";
import { Check, ClipboardCopy } from "lucide-react";
import type { DecisionAgentPromptKind, DecisionRecord } from "@repowise-dev/types/decisions";
import type { DocsMenuItem } from "../docs/docs-more-menu";
import { stripMarkdown } from "../lib/format";
import { Button } from "../ui/button";

/** The verb that turns a background record into a decision in force. */
export const PUT_IN_FORCE_LABEL = "Put in force";

/** Pin or unpin, the same words and titles wherever the verb is drawn. */
export const PIN_LABEL = "Pin";
export const UNPIN_LABEL = "Unpin";
export const PIN_TITLE = "Hold it as law: an agent asks a person before replacing it";
export const UNPIN_TITLE = "It stays in force; agents may replace it again";

/** A pinned decision's mark: a grey word, with the sentence on hover. */
export function PinnedMark() {
  return (
    <span
      className="whitespace-nowrap text-xs text-[var(--color-text-tertiary)]"
      title="Pinned: a person holds it as law, and an agent asks before replacing it."
    >
      Pinned
    </span>
  );
}

/** The prompts the server renders about one record. */
export type DecisionRecordPromptKind = Extract<
  DecisionAgentPromptKind,
  "review" | "edit" | "veto" | "pin" | "unpin"
>;

/** The currencies of a decision that has left force. */
const RETIRED_CURRENCIES: ReadonlySet<string> = new Set(["superseded", "dismissed", "stale"]);

/**
 * Which prompts a record gets, primary first: a background record the check;
 * a decision in force change, veto, and pin or unpin; a retired or dismissed
 * one none, since it was settled and checking it again would undo that.
 */
export function recordPromptKinds(
  d: Pick<DecisionRecord, "currency" | "pinned" | "status">,
): DecisionRecordPromptKind[] {
  if (d.currency == null) return d.status === "proposed" ? ["review"] : [];
  if (RETIRED_CURRENCIES.has(d.currency)) return [];
  return ["edit", "veto", d.pinned ? "unpin" : "pin"];
}

/** Each record prompt as a menu item names it. */
export const RECORD_PROMPT_MENU_LABEL: Record<DecisionRecordPromptKind, string> = {
  review: "Copy prompt to check it",
  edit: "Copy prompt to change it",
  veto: "Copy prompt to veto it",
  pin: "Copy prompt to pin it",
  unpin: "Copy prompt to unpin it",
};

/** What a copied record prompt asks, for the status line. */
const RECORD_PROMPT_VERB: Record<DecisionRecordPromptKind, string> = {
  review: "check",
  edit: "change",
  veto: "veto",
  pin: "pin",
  unpin: "unpin",
};

/** The prompts in `kinds` as menu items. The menu stays put, so a copy hands focus back. */
export function promptMenuItems(
  kinds: readonly DecisionRecordPromptKind[],
  onCopy: (kind: DecisionRecordPromptKind) => void,
): DocsMenuItem[] {
  return kinds.map((kind) => ({
    key: `prompt-${kind}`,
    label: RECORD_PROMPT_MENU_LABEL[kind],
    restoresFocus: true,
    onSelect: () => onCopy(kind),
  }));
}

/** Pin or Unpin, whichever the record is not. */
export function pinMenuItem(
  pinned: boolean,
  disabled: boolean,
  onToggle: (pinned: boolean) => void,
): DocsMenuItem {
  return {
    key: "pin",
    label: pinned ? UNPIN_LABEL : PIN_LABEL,
    description: pinned ? UNPIN_TITLE : PIN_TITLE,
    disabled,
    // The record stays, so focus goes back to its menu button.
    restoresFocus: true,
    onSelect: () => onToggle(!pinned),
  };
}

export interface InForceVerbs {
  onPin?: ((decision: DecisionRecord, pinned: boolean) => void) | undefined;
  onReaffirm?: ((decision: DecisionRecord) => void) | undefined;
}

/**
 * The person's own verbs on a decision in force: pin or unpin, and reaffirm
 * where its files moved. Each is drawn only when its handler is given.
 */
export function inForceManualItems(
  d: DecisionRecord,
  { onPin, onReaffirm }: InForceVerbs,
  pending: boolean,
): DocsMenuItem[] {
  const items: DocsMenuItem[] = [];
  if (onPin) items.push(pinMenuItem(d.pinned === true, pending, (pinned) => onPin(d, pinned)));
  if (onReaffirm && d.currency === "needs_review") {
    items.push({
      key: "reaffirm",
      label: "Still holds (reaffirm)",
      description: "Still right after re-reading it: mark it current again",
      disabled: pending,
      restoresFocus: true,
      onSelect: () => onReaffirm(d),
    });
  }
  return items;
}

/** The main button of a record's drawer and page: copies its prompt. */
export function CopyPromptVerb({
  copied,
  onCopy,
  title,
}: {
  copied: boolean;
  onCopy: () => void;
  /** What the prompt asks for, on hover. */
  title?: string | undefined;
}) {
  const Icon = copied ? Check : ClipboardCopy;
  return (
    <Button size="sm" title={title} onClick={onCopy}>
      <Icon aria-hidden className="h-3.5 w-3.5" />
      {copied ? "Copied" : "Copy prompt"}
    </Button>
  );
}

type RecordPromptLoader = (
  decision: DecisionRecord,
  kind: DecisionRecordPromptKind,
) => Promise<string | null | undefined>;

/** The copy verb, the record whose prompt was just copied, and the line that says so. */
export type RecordPromptCopy = ReturnType<typeof useRecordPromptCopy>;

/**
 * Copies one record's prompt, which the host reads from the server, and says
 * so on the status line. The write starts inside the click with the text
 * still on its way, because Safari only lets a page write the clipboard
 * during the gesture; a browser without promised items takes the plain write.
 */
export function useRecordPromptCopy(load: RecordPromptLoader | undefined) {
  const [note, setNote] = React.useState("");
  const [copied, setCopied] = React.useState<string | null>(null);
  const timer = React.useRef<ReturnType<typeof setTimeout> | null>(null);
  // The latest copy wins: a slower earlier read must not report over a later
  // one, or the line would name a record the clipboard does not hold.
  const latest = React.useRef(0);
  React.useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );
  const copy = React.useCallback(
    (d: DecisionRecord, kind: DecisionRecordPromptKind) => {
      if (!load) return;
      const title = stripMarkdown(d.title);
      const run = ++latest.current;
      void copyPending(load(d, kind)).then((ok) => {
        if (run !== latest.current) return;
        setCopied(ok ? d.id : null);
        setNote(
          ok
            ? `Copied the prompt to ${RECORD_PROMPT_VERB[kind]} "${title}". Paste it into your agent.`
            : `Couldn't copy the prompt for "${title}".`,
        );
        if (timer.current) clearTimeout(timer.current);
        timer.current = setTimeout(() => {
          setCopied(null);
          setNote("");
        }, 4000);
      });
    },
    [load],
  );
  return { copy, copied, note };
}

export async function copyPending(pending: Promise<string | null | undefined>): Promise<boolean> {
  const text = pending.then((t) => {
    if (!t) throw new Error("No prompt for this record.");
    return t;
  });
  // Observed here so a refused read never surfaces as an unhandled rejection.
  text.catch(() => undefined);
  try {
    if (typeof ClipboardItem !== "undefined" && typeof navigator.clipboard?.write === "function") {
      try {
        await navigator.clipboard.write([
          new ClipboardItem({
            "text/plain": text.then((t) => new Blob([t], { type: "text/plain" })),
          }),
        ]);
        return true;
      } catch {
        // No promised clipboard items here: the plain write below. Safari has
        // let go of the gesture by then, so it reports false there.
      }
    }
    await navigator.clipboard.writeText(await text);
    return true;
  } catch {
    return false;
  }
}
