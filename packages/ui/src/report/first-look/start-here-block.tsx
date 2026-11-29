"use client";

import { ArrowRight, Link2 } from "lucide-react";
import type { AgentPromptFlavor } from "@repowise-dev/types/agent-prompts";
import type { FirstLookLivingItem, FirstLookLivingReport } from "@repowise-dev/types/first-look";
import { useAiPromptAction } from "../../health/ai-prompt-action";
import { AiPromptButton } from "../../health/ai-prompt-button";
import { formatDate, formatNumber } from "../../lib/format";
import { renderActionTitle as inline } from "../../overview/next-actions";
import { BUTTON } from "./controls";
import { FIRST_LOOK_COPY_EN, type FirstLookCopy } from "./copy";
import { ItemPlace } from "./first-look-report";
import { progress } from "./living";
import type { LinkLike } from "./sections";

/** The report's "Start here" items, in its order: `report.top`, which core picks from open items. */
export function startHereItems(report: FirstLookLivingReport): FirstLookLivingItem[] {
  const byId = new Map(report.sections.flatMap((s) => s.items).map((i) => [i.id, i]));
  return report.top.map((id) => byId.get(id)).filter((i): i is FirstLookLivingItem => i != null);
}

export interface StartHereBlockProps {
  report: FirstLookLivingReport;
  /** The report page. */
  href: string;
  /** An item's agent prompt, as the report's own prompt button loads it. */
  loadPrompt: (itemId: string, flavor: AgentPromptFlavor) => Promise<string>;
  /** Copies the report's link; omitted, the Share button is not shown. */
  onShare?: (() => void) | undefined;
  copy?: FirstLookCopy;
  LinkComponent?: LinkLike;
}

/**
 * Overview's "Start here": the report's top items, each with its prompt, and
 * the ways into the report. The list is the report's own (`report.top`), so a
 * person marking an item done on either page moves the next one up on both.
 */
export function StartHereBlock({
  report,
  href,
  loadPrompt,
  onShare,
  copy = FIRST_LOOK_COPY_EN,
  LinkComponent,
}: StartHereBlockProps) {
  const Link: LinkLike = LinkComponent ?? "a";
  const { openPrompt, promptModal } = useAiPromptAction();
  const items = startHereItems(report);
  const first = report.baseline?.stamp ?? null;
  const resolved = progress(report).resolved;
  const text = (item: FirstLookLivingItem) => report.prose?.items?.[item.id] ?? item.rule;
  return (
    <section aria-labelledby="start-here" className="flex flex-col">
      <div className="flex flex-wrap items-baseline gap-x-4 gap-y-2">
        <h2 id="start-here" className="m-0 text-lg font-semibold text-[var(--color-text-primary)]">
          {copy.startHere}
        </h2>
        <p className="m-0 min-w-0 flex-1 basis-[280px] text-[13px] text-[var(--color-text-secondary)]">
          {copy.startHereLede}
          {first && resolved > 0 ? (
            <>
              {" "}
              <span className="tabular-nums">
                {copy.resolvedSince(formatNumber(resolved), formatDate(first.created_at))}
              </span>
            </>
          ) : null}
        </p>
        <span className="flex items-center gap-3">
          <Link
            href={href}
            className="inline-flex items-center gap-1 rounded-sm text-[13px] font-medium text-[var(--color-accent-primary)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
          >
            {copy.openReport}
            <ArrowRight aria-hidden className="size-3.5" />
          </Link>
          {onShare ? (
            <button type="button" className={BUTTON} onClick={onShare}>
              <Link2 aria-hidden className="size-3.5" />
              {copy.shareReport}
            </button>
          ) : null}
        </span>
      </div>
      {items.length ? (
        <ol className="m-0 mt-3 list-none border-t border-[var(--color-border-default)] p-0">
          {items.map((item, n) => (
            <li
              key={item.id}
              className="grid grid-cols-[20px_minmax(0,1fr)] items-start gap-x-3 gap-y-2 border-b border-[var(--color-border-default)] py-3.5 sm:grid-cols-[24px_100px_minmax(0,1fr)_auto]"
            >
              <span className="pt-0.5 font-mono text-xs text-[var(--color-text-tertiary)]">{n + 1}</span>
              <span className="hidden pt-px text-[13px] text-[var(--color-text-secondary)] sm:block">
                {copy.stripTitle[item.section] ?? item.section}
              </span>
              <span className="min-w-0 text-sm leading-relaxed text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
                {inline(text(item))}
                <ItemPlace item={item} />
              </span>
              <span className="col-start-2 sm:col-start-auto">
                <AiPromptButton
                  label={copy.copyPrompt}
                  ariaLabel={`${copy.copyPrompt}: ${text(item).split("`").join("")}`}
                  onClick={() =>
                    openPrompt({
                      title: text(item).split("`").join(""),
                      filePath: item.locations[0]?.path ?? null,
                      promptSource: (flavor) => loadPrompt(item.id, flavor),
                    })
                  }
                />
              </span>
            </li>
          ))}
        </ol>
      ) : null}
      {promptModal}
    </section>
  );
}
