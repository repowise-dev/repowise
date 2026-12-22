import type { ElementType, ReactNode } from "react";
import { BookOpen } from "lucide-react";
import { EmptyState } from "../shared/empty-state";
import { formatDateTime } from "../lib/format";
import type { DocumentSymbolRef, FileWikiPageRef } from "@repowise-dev/types/files";
import { RelativeTime } from "../shared/relative-time";

interface FileDocTabProps {
  wikiPage: FileWikiPageRef | null;
  /** Rendered wiki or repository Markdown (the host renders markdown its own way). */
  docSlot?: ReactNode | undefined;
  /** The repository's own documents naming this file, rendered below the page. */
  referencesPanel?: ReactNode | undefined;
  documentSymbols?: DocumentSymbolRef[] | undefined;
  documentSymbolCount?: number | undefined;
  symbolHref?: ((id: string) => string) | undefined;
  LinkComponent?: ElementType | undefined;
}

export function FileDocTab({
  wikiPage,
  docSlot,
  referencesPanel,
  documentSymbols = [],
  documentSymbolCount = documentSymbols.length,
  symbolHref,
  LinkComponent: Link = "a",
}: FileDocTabProps) {
  if (!wikiPage && docSlot == null) {
    return (
      <div className="space-y-6">
        <EmptyState
          titleAs="h2"
          icon={<BookOpen className="h-8 w-8" />}
          title="No documentation page for this file"
          description="Repowise writes pages for the files that carry a repository's shape. Re-run the index with a wider page budget to bring this one in."
        />
        {referencesPanel}
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* The freshness marker lives in the header, where it sits beside the
          score and is on screen from whichever tab you arrive on. Repeating it
          here would be a badge on a row that already carries one. What is
          local to this tab is when the page was written.

          "Open in Documentation" used to sit here too, which made the one link
          out of this page reachable only from the tab that already renders the
          page. It is in the header now, so a reader on Health or Dependencies
          can see it. Leaving a second copy here would be two doors to one
          destination on one screen. */}
      {wikiPage?.updated_at && (
        <p
          className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]"
          title={formatDateTime(wikiPage.updated_at)}
        >
          Written <RelativeTime date={wikiPage.updated_at} />
        </p>
      )}

      {wikiPage?.human_notes && (
        <div className="border-l-2 border-[var(--color-text-tertiary)] pl-4">
          <p className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
            Team notes
          </p>
          <p className="mt-1.5 whitespace-pre-wrap text-sm leading-relaxed text-[var(--color-text-secondary)]">
            {wikiPage.human_notes}
          </p>
        </div>
      )}

      {/* No `prose` wrapper — rule 12. Tailwind Typography is banned on our
          markdown: every element the renderer emits is already themed through
          our tokens, `code::before/::after` prints literal backticks into the
          page, and `prose-invert` is a static class that cannot follow the
          theme. If the markdown needs a style, it gets styled in the renderer. */}
      <article data-chat-selection="" className="max-w-none overflow-hidden">
        {docSlot}
      </article>

      {symbolHref && documentSymbols.length > 0 && (
        <section className="space-y-2">
          <h2 className="text-sm font-semibold">Code this document refers to</h2>
          <ul className="space-y-2 text-sm">
            {documentSymbols.map((symbol) => (
              <li key={symbol.symbol_id} className="flex flex-wrap items-baseline gap-x-2">
                <Link
                  href={symbolHref(symbol.symbol_id)}
                  className="font-mono text-[var(--color-text-primary)] underline"
                >
                  {symbol.name}
                </Link>
                <span className="break-all font-mono text-xs text-[var(--color-text-secondary)]">
                  {symbol.file_path}
                </span>
              </li>
            ))}
          </ul>
          {documentSymbolCount > documentSymbols.length && (
            <p className="text-xs text-[var(--color-text-secondary)]">
              Showing {documentSymbols.length} of {documentSymbolCount} symbols.
            </p>
          )}
        </section>
      )}

      {referencesPanel}
    </div>
  );
}
