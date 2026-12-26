import { getTranslations } from "next-intl/server";
import { withInlineCode } from "@repowise-dev/ui/shared/inline-code";
import type { ChangeNarrative } from "@repowise-dev/types/changes";

/** A field the model answered "none" says nothing, so it is not shown. */
function said(text: string | null | undefined): text is string {
  return !!text && text.trim().toLowerCase() !== "none";
}

/**
 * The change in plain words, the page's lead: the headline, then what is
 * different, how it works, what it did to the structure and what to keep in
 * mind. Written by the repository's configured model from the diff and the
 * measured facts below; absent without a model, so the page leads with health.
 */
export async function ChangeSummary({ summary }: { summary: ChangeNarrative | null | undefined }) {
  if (!summary) return null;
  const t = await getTranslations("views.changes");
  const rows = (
    [
      ["summaryHow", summary.mechanism],
      ["summaryStructure", summary.architecture],
      ["summaryWatch", summary.watch],
    ] as const
  ).filter(([, text]) => said(text));
  return (
    <section aria-labelledby="change-summary" className="space-y-2">
      <h2 id="change-summary" className="text-[11px] font-medium uppercase tracking-wide text-[var(--color-text-tertiary)]">
        {t("summaryLabel")}
      </h2>
      <p className="text-base font-medium text-[var(--color-text-primary)]">{withInlineCode(summary.headline)}</p>
      {said(summary.before_after) && (
        <p className="max-w-3xl text-sm text-[var(--color-text-secondary)]">{withInlineCode(summary.before_after)}</p>
      )}
      {rows.length > 0 && (
        <dl className="max-w-3xl space-y-1 text-xs text-[var(--color-text-secondary)]">
          {rows.map(([key, text]) => (
            <div key={key} className="grid grid-cols-[7rem_1fr] gap-x-3">
              <dt className="text-[var(--color-text-tertiary)]">{t(key)}</dt>
              <dd>{withInlineCode(text ?? "")}</dd>
            </div>
          ))}
        </dl>
      )}
      <p className="text-[11px] text-[var(--color-text-tertiary)]">{t("summaryNote")}</p>
    </section>
  );
}
