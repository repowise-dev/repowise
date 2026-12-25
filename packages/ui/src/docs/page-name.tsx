import type { ReactNode } from "react";
import { Fragment } from "react";
import { SlashBreaks } from "../shared/file-path";
import { cn } from "../lib/cn";

/** Page types titled "<Kind>: <path>". Their path is what a reader has to scan. */
const PATH_TITLED = new Set(["file_page", "api_contract", "infra_page", "symbol_spotlight"]);

export interface PageRef {
  title: string;
  page_type: string;
  target_path: string;
}

/**
 * The file, and the symbol in it, a page is titled after, or null when the
 * title is a name of its own ("Request Handling"). The stored title is not
 * changed: this only decides how it is set on screen.
 */
export function pagePath(page: PageRef): { path: string; symbol?: string } | null {
  const target = page.target_path;
  if (!target || !PATH_TITLED.has(page.page_type) || !page.title.endsWith(`: ${target}`)) return null;
  const cut = target.indexOf("::");
  return cut < 0 ? { path: target } : { path: target.slice(0, cut), symbol: target.slice(cut + 2) };
}

/** What such a page is called: the symbol, else the file name. */
export function pageHeading({ path, symbol }: { path: string; symbol?: string }): string {
  return symbol ?? path.slice(path.lastIndexOf("/") + 1);
}

/** The type and target a page id (`file_page:src/a.py`) carries. */
export function pageRefFromId(id: string, title: string): PageRef {
  const colon = id.indexOf(":");
  return { title, page_type: id.slice(0, colon), target_path: id.slice(colon + 1) };
}

/** A name that may wrap after `/ . _ :` or between camelCase words, never cut. `className` can limit where that applies. */
export function SoftBreaks({ text, className }: { text: string; className?: string }) {
  return text.split(/(?<=[/._:])(?=\w)|(?<=[a-z\d])(?=[A-Z])/).map((part, i) => (
    <Fragment key={i}>
      {i > 0 ? <wbr className={className} /> : null}
      {part}
    </Fragment>
  ));
}

/** A page in a rail list: a file or symbol by its own name with where it lives below, any other page by its title. */
export function PageName({ page, note }: { page: PageRef; note?: string | undefined }) {
  const file = pagePath(page);
  const slash = file ? file.path.lastIndexOf("/") : -1;
  const where = file?.symbol ? file.path : file && slash > 0 ? file.path.slice(0, slash) : "";
  return (
    <>
      <span className="block leading-snug [overflow-wrap:anywhere]">
        {file ? <SoftBreaks text={pageHeading(file)} /> : page.title}
      </span>
      {(where || note) && (
        <span className="mt-0.5 block text-[11px] leading-snug text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">
          <SlashBreaks text={where} />
          {where && note ? " \u00b7 " : ""}
          {note && <span className="whitespace-nowrap">{note}</span>}
        </span>
      )}
    </>
  );
}

/** The one label style of the rail's sections. */
export function RailLabel({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <p className={cn("mb-2.5 text-xs font-medium text-[var(--color-text-primary)]", className)}>
      {children}
    </p>
  );
}
