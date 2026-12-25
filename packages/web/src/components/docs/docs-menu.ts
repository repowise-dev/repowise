import { Download, FileText, FolderArchive, Presentation, Search, Sparkles } from "lucide-react";
import type { DocsMenuGroup } from "@repowise-dev/ui/docs/docs-more-menu";
import { READER_PERSONAS, type ReaderPersona } from "@repowise-dev/ui/docs/reader-persona";

type Translate = (key: string, values?: Record<string, number>) => string;

export interface DocsMenuInput {
  t: Translate;
  /** Opens the search through the text of every page (also ⌘K). */
  onSearch: () => void;
  /** The bulk model action, null when nothing is left to write or it is asked elsewhere. */
  write: { count: number; running: boolean; open: () => void } | null;
  /** A page is open, so "Export this page" applies. */
  hasPage: boolean;
  onExportPage: () => void;
  onExportAll: () => void;
  /** An export is running; its items wait until it finishes. */
  exporting: boolean;
  zipHref: string;
  /** Present opens only when the deck has pages to draw on. */
  onPresent: (() => void) | null;
  /** The reader-level choice, null where it changes nothing on the page. */
  reader: { persona: ReaderPersona; setPersona: (next: ReaderPersona) => void } | null;
}

/**
 * The explorer's More items, grouped by kind: everything that acts on the wiki
 * and is not reading. The bulk model action also sits above the pages tree;
 * this copy is the way to it when the tree is closed. The view links come from
 * the header.
 */
export function buildDocsMenuGroups(input: DocsMenuInput): DocsMenuGroup[] {
  const { t, onPresent, reader, write } = input;
  return [
    {
      key: "wiki",
      items: [
        { key: "search", label: t("explorer.menu.search"), icon: Search, onSelect: input.onSearch, shortcut: "⌘K" },
        ...(write
          ? [{ key: "write-all", label: t("bulk.button", { count: write.count }), icon: Sparkles, tone: "model" as const, onSelect: write.open, disabled: write.running }]
          : []),
      ],
    },
    {
      key: "export",
      items: [
        ...(input.hasPage
          ? [{ key: "export-page", label: t("explorer.menu.exportPage"), icon: Download, onSelect: input.onExportPage, disabled: input.exporting }]
          : []),
        { key: "export-all", label: t("explorer.menu.exportAll"), icon: FileText, onSelect: input.onExportAll, disabled: input.exporting },
        { key: "export-zip", label: t("explorer.menu.exportZip"), icon: FolderArchive, href: input.zipHref, download: true },
      ],
    },
    {
      key: "present",
      items: onPresent
        ? [{ key: "present", label: t("explorer.menu.present"), icon: Presentation, onSelect: onPresent }]
        : [],
    },
    {
      key: "reader",
      label: t("explorer.menu.readerLevel"),
      items: reader
        ? READER_PERSONAS.map((p) => ({
            key: `reader-${p.value}`,
            label: p.label,
            checked: reader.persona === p.value,
            onSelect: () => reader.setPersona(p.value),
          }))
        : [],
    },
  ];
}
