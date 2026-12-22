"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowRight, Sparkles } from "lucide-react";
import { useTranslations } from "next-intl";

import type { AskSuggestion } from "@/lib/overview-ask";
import { providerSetupHref } from "@/lib/utils/page-href";
import { useCanAsk } from "@/components/setup/use-setup";

/** Copy keys, resolved inside the component so the row follows the locale. */
const PLACEHOLDER_KEY = "ask.placeholder";

/**
 * One input row that deep-links into chat.
 *
 * The card this replaces was one of four equal tiles at the bottom of the
 * page, which put a text input beside a chart and a blurb as though they were
 * the same kind of object. Asking a question is an action, so it gets a
 * control, not a card.
 *
 * The ember rail and the sparkle are the page's only ornament, spent here on
 * purpose: this is the one row that does something rather than reporting
 * something, and it needs to look different enough to be found.
 *
 * It reflects what the reader can do. With a model (a key or a local one),
 * the composer and two suggestions, more on request. With none, the composer
 * stays so a question can be written down, kept in this browser while the
 * reader connects a model, and the row offers what the index answers without
 * one. Unknown (the providers read failed) reads as available: Chat itself
 * says what is missing if anything is.
 */
/** Where a question typed before a model was connected waits, per repository. */
const DRAFT_PREFIX = "repowise:overview-ask:";
/** Suggestions shown before "More". */
const SHOWN = 2;

export function AskAnythingRow({
  repoId,
  suggestions,
}: {
  repoId: string;
  /** Openers built from this repo's data (`overviewAskSuggestions`). Concrete
   *  beats "Ask me anything": most people stall at a blank box because they
   *  cannot tell what it can answer. */
  suggestions: AskSuggestion[];
}) {
  const t = useTranslations("overview");
  const router = useRouter();
  const canAsk = useCanAsk(repoId);
  const [question, setQuestion] = useState("");
  const [more, setMore] = useState(false);
  // "More" leaves the row once pressed: focus moves to the first suggestion it revealed.
  const firstRevealed = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    if (more) firstRevealed.current?.focus();
  }, [more]);
  const draftKey = `${DRAFT_PREFIX}${repoId}`;

  // A question kept from before a model was connected comes back, once.
  useEffect(() => {
    try {
      const kept = window.localStorage.getItem(draftKey);
      // Never over what the reader has already typed.
      if (kept) setQuestion((current) => current || kept);
    } catch {
      /* blocked storage: nothing was kept */
    }
  }, [draftKey]);

  function keep(q: string) {
    try {
      if (q.trim()) window.localStorage.setItem(draftKey, q);
      else window.localStorage.removeItem(draftKey);
    } catch {
      /* blocked storage: the question is not kept */
    }
  }

  /** `typed`: the composer's own question, whose kept draft is spent once it is sent. */
  function ask(q: string, typed = false) {
    const trimmed = q.trim();
    if (!canAsk) {
      // Go connect a model; a question written down is back here afterwards.
      if (trimmed) keep(trimmed);
      router.push(providerSetupHref(repoId));
      return;
    }
    if (!trimmed) return;
    if (typed) keep("");
    router.push(`/repos/${repoId}/chat?q=${encodeURIComponent(trimmed)}`);
  }

  const shown = more ? suggestions : suggestions.slice(0, SHOWN);
  const base = `/repos/${repoId}`;

  return (
    <div className="flex flex-col gap-2.5">
      {/* The field's focus ring sits on the whole composer, drawn as the shared
          ring is (2px --color-focus-ring outline, 2px offset): an outline, so
          it stays in forced-colors mode, and only for the field, so a focused
          Ask button shows its own ring and not two. The field itself takes
          none (`!outline-none`, as the chat composer's does), since the
          unlayered global `:focus-visible` rule would draw a second ring. */}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          ask(question, true);
        }}
        className="group relative flex items-center gap-2.5 overflow-hidden rounded-lg border border-[var(--color-border-default)] bg-[var(--color-bg-elevated)] py-2 pl-3.5 pr-2 transition-colors focus-within:border-[var(--color-border-hover)] has-[input:focus-visible]:outline-2 has-[input:focus-visible]:outline-offset-2 has-[input:focus-visible]:outline-[var(--color-focus-ring)]"
      >
        {/* Plum rail on the leading edge. This was the Code Health hero's
            ember, borrowed so the two read as related; the row is now on the
            model accent, and a warm rail under a plum icon and a plum submit
            would read as two systems arguing over one control. Same device,
            same quarter width, following the row's own meaning. */}
        <span
          aria-hidden
          className="absolute inset-y-0 left-0 w-[3px]"
          style={{ background: "var(--gradient-plum)" }}
        />
        <Sparkles
          aria-hidden
          className="h-3.5 w-3.5 shrink-0 text-[var(--color-model)] transition-transform group-focus-within:scale-110 motion-reduce:transition-none"
        />
        <label htmlFor="overview-ask" className="sr-only">
          {t("ask.label")}
        </label>
        <input
          id="overview-ask"
          value={question}
          onChange={(e) => {
            setQuestion(e.target.value);
            keep(e.target.value);
          }}
          placeholder={t(canAsk ? PLACEHOLDER_KEY : "ask.placeholderNoModel")}
          className="min-w-0 flex-1 bg-transparent text-xs text-[var(--color-text-primary)] placeholder:text-[var(--color-text-tertiary)] !outline-none"
        />
        {canAsk ? (
          <button
            type="submit"
            disabled={!question.trim()}
            className="inline-flex shrink-0 items-center gap-1 rounded-md bg-[var(--color-model)] px-2.5 py-1 text-xs font-medium text-[var(--color-text-on-model)] transition hover:bg-[var(--color-model-hover)] disabled:opacity-40"
          >
            {t("ask.submit")}
            <ArrowRight className="h-3 w-3" />
          </button>
        ) : (
          <button
            type="submit"
            className="inline-flex shrink-0 items-center gap-1 rounded-md border border-[var(--color-border-default)] px-2.5 py-1 text-xs font-medium text-[var(--color-text-secondary)] transition hover:border-[var(--color-border-hover)] hover:text-[var(--color-text-primary)]"
          >
            {t("ask.connectModel")}
          </button>
        )}
      </form>

      {canAsk ? (
        <div className="flex flex-wrap items-center gap-1.5">
          {shown.map((s, i) => (
            <button
              key={s.prompt}
              ref={i === SHOWN ? firstRevealed : undefined}
              type="button"
              onClick={() => ask(s.prompt)}
              title={s.prompt}
              className="max-w-full rounded-full border border-[var(--color-border-default)] px-2.5 py-1 text-left text-xs [overflow-wrap:anywhere] text-[var(--color-text-secondary)] transition-colors hover:border-[var(--color-model)] hover:text-[var(--color-model)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
            >
              {s.label}
            </button>
          ))}
          {!more && suggestions.length > SHOWN && (
            <button
              type="button"
              onClick={() => setMore(true)}
              className="px-1.5 py-1 text-xs text-[var(--color-text-tertiary)] hover:text-[var(--color-text-primary)] focus-visible:rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
            >
              {t("ask.more")}
            </button>
          )}
        </div>
      ) : (
        // What the index answers without a model.
        <p className="m-0 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-[var(--color-text-tertiary)]">
          <span>{t("ask.withoutModel")}</span>
          {(
            [
              ["docs", `${base}/docs`],
              ["graph", `${base}/knowledge-graph`],
              ["hotspots", `${base}/hotspots`],
            ] as const
          ).map(([key, href]) => (
            <Link
              key={key}
              href={href}
              className="text-[var(--color-text-secondary)] underline decoration-[var(--color-border-default)] underline-offset-4 hover:text-[var(--color-text-primary)] hover:decoration-current"
            >
              {t(`ask.explore.${key}`)}
            </Link>
          ))}
        </p>
      )}
    </div>
  );
}
