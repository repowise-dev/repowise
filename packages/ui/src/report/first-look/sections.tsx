"use client";

import type { ElementType, ReactNode } from "react";
import {
  Layers,
  Trash2,
  Zap,
  type LucideIcon,
} from "lucide-react";
import {
  firstLookSectionCap,
  type FirstLookLivingItem,
  type FirstLookMark,
  type FirstLookRouteKey,
} from "@repowise-dev/types/first-look";
import { cn } from "../../lib/cn";
import { formatNumber } from "../../lib/format";
import { renderActionTitle as inline } from "../../overview/next-actions";
import { SlashBreaks } from "../../shared/file-path";
import { ACTION_LINK } from "../../shared/link-styles";
import { PageSection } from "../../workspace/page-section";
import { BODY, CONTROL, ItemPromptButton, MarkMenu, SectionPromptButton } from "./controls";
import type { FirstLookCopy } from "./copy";
import { factNumber, isClosed, sectionLayout, statusOf, type LivingSection } from "./living";
import { VIEW_ICONS } from "../../view-icons";

/** Injected link component (e.g. Next's Link); defaults to a plain anchor. */
export type LinkLike = ElementType<{ href: string; className?: string; children: ReactNode }>;

/** A shell's URL for a route key, or null where the shell has no such page. */
export type FirstLookHrefFor = (
  route: FirstLookRouteKey,
  params: Record<string, string | number>,
) => string | null;

export const SECTION_ICON: Record<string, LucideIcon> = {
  security: VIEW_ICONS.security,
  performance: Zap,
  health: VIEW_ICONS.codeHealth,
  tests: VIEW_ICONS.tests,
  dead_code: Trash2,
  docs: VIEW_ICONS.docs,
  decisions: VIEW_ICONS.decisions,
  hygiene: Layers,
  ownership: VIEW_ICONS.ownership,
};

export const sectionIcon = (key: string): LucideIcon => SECTION_ICON[key] ?? Layers;

/** The page a section's "more in the app" link opens, where a route key names one. */
const SECTION_ROUTE: Partial<Record<string, FirstLookRouteKey>> = {
  security: "security",
  health: "health_file",
  dead_code: "dead_code",
  docs: "docs_drift",
  decisions: "decision",
  ownership: "ownership",
};

/** A section's page in the shell, where a route key names one and the shell has it. */
export function sectionHref(key: string, hrefFor: FirstLookHrefFor): string | null {
  const route = SECTION_ROUTE[key];
  return route ? hrefFor(route, {}) : null;
}

/** Rows a compact table shows before "more in the app". */
const TABLE_ROWS = { functions: 6, dead_code: 5, documents: 4 } as const;

export interface SectionHandlers {
  copy: FirstLookCopy;
  hrefFor: FirstLookHrefFor;
  Link: LinkLike;
  text: (item: FirstLookLivingItem) => string;
  onItemPrompt: (item: FirstLookLivingItem) => void;
  onSectionPrompt: (key: string) => void;
  onMark?: ((item: FirstLookLivingItem, mark: FirstLookMark, reason: string | null) => void) | undefined;
}

/** What became of an item, in a grey word. */
function StatusWord({ item, copy }: { item: FirstLookLivingItem; copy: FirstLookCopy }) {
  const status = statusOf(item);
  if (!status) return null;
  return (
    <span
      data-status={status}
      title={item.status_reason ?? undefined}
      className="whitespace-nowrap text-xs font-normal text-[var(--color-text-tertiary)]"
    >
      {copy.status[status]}
      {/* The reason is the tooltip; a table row has no fine print to carry it, so say it here too. */}
      {item.status_reason ? <span className="sr-only">: {item.status_reason}</span> : null}
    </span>
  );
}

function Place({ href, Link, children }: { href: string | null; Link: LinkLike; children: ReactNode }) {
  const cls = "font-mono text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]";
  return href ? (
    <Link href={href} className={cn(cls, "hover:text-[var(--color-text-primary)] hover:underline")}>
      {children}
    </Link>
  ) : (
    <span className={cls}>{children}</span>
  );
}

function fineLine(item: FirstLookLivingItem, copy: FirstLookCopy): string {
  const parts: string[] = [];
  if (item.section === "security") parts.push(copy.valuesRedacted);
  else parts.push(copy.confidence(item.confidence));
  parts.push(copy.effort(item.effort));
  if (item.status_reason) parts.push(`"${item.status_reason}"`);
  return parts.join(" · ");
}

/** One finding as a list row: its sentence, where it is, and the quiet controls. */
export function ItemRow({ item, h }: { item: FirstLookLivingItem; h: SectionHandlers }) {
  const closed = isClosed(item);
  const text = h.text(item);
  const more = item.locations_total - item.locations.length;
  // A symbol tells places apart only where one file holds several of the item's places.
  const paths = item.locations.map((l) => l.path);
  const shared = new Set(paths.filter((p, i) => paths.indexOf(p) !== i));
  return (
    <li
      id={item.id}
      data-status={item.status}
      className="group relative flex scroll-mt-20 flex-col gap-1 border-b border-[var(--color-border-default)] py-3 [break-inside:avoid]"
    >
      <span
        className={cn(
          "font-medium [overflow-wrap:anywhere] md:pr-20",
          closed && "text-[var(--color-text-secondary)] line-through decoration-[var(--color-text-tertiary)]",
        )}
      >
        {inline(text)}
      </span>
      {item.locations.length ? (
        <div className="flex flex-col gap-0.5">
          {item.locations.map((loc, n) => (
            <Place
              key={`${n}:${loc.path}`}
              Link={h.Link}
              href={h.hrefFor("file", loc.line ? { path: loc.path, line: loc.line } : { path: loc.path })}
            >
              <SlashBreaks text={loc.path} />
              {loc.line ? `:${loc.line}` : null}
              {loc.symbol && shared.has(loc.path) ? (
                <span className="text-[var(--color-text-tertiary)]"> {loc.symbol}</span>
              ) : null}
            </Place>
          ))}
          {more > 0 ? <Place href={null} Link={h.Link}>+ {formatNumber(more)}</Place> : null}
        </div>
      ) : null}
      <span className="text-xs text-[var(--color-text-tertiary)]">
        {item.severity === "act_now" && !closed ? (
          <>
            <span className="font-medium text-[var(--color-error)]">{h.copy.severity.act_now}</span> ·{" "}
          </>
        ) : null}
        {fineLine(item, h.copy)}
        {statusOf(item) ? (
          <>
            {" · "}
            <StatusWord item={item} copy={h.copy} />
          </>
        ) : null}
      </span>
      {item.status !== "resolved" ? (
        <span
          className={cn(
            CONTROL,
            // Hidden until pointed at only where there is a pointer that can hover.
            "-ml-2 flex gap-0.5 md:absolute md:right-0 md:top-2 md:transition-opacity motion-reduce:transition-none [@media(hover:hover)]:md:opacity-0 md:group-focus-within:opacity-100 md:group-hover:opacity-100",
          )}
        >
          {h.onMark ? <MarkMenu copy={h.copy} label={text} onMark={(m, r) => h.onMark?.(item, m, r)} /> : null}
          <ItemPromptButton copy={h.copy} label={text} onCopy={() => h.onItemPrompt(item)} />
        </span>
      ) : null}
    </li>
  );
}

const TH =
  "border-b border-[var(--color-border-default)] pb-1.5 pr-2.5 pt-2 text-left font-mono text-[10px] font-normal uppercase tracking-[0.04em] text-[var(--color-text-tertiary)] align-bottom sm:whitespace-nowrap";
const TD = "border-b border-[var(--color-border-default)] py-2 pr-2.5 align-baseline";
const NUM = "text-right font-mono text-xs tabular-nums";

const num = (v: number | null) => (v == null ? "—" : formatNumber(v));

function PathCell({ item, h, label }: { item: FirstLookLivingItem; h: SectionHandlers; label?: ReactNode }) {
  const loc = item.locations[0];
  const href = h.hrefFor(item.link.route, item.link.params);
  const path = loc ? `${loc.path}${loc.line ? `:${loc.line}` : ""}` : item.rule;
  const sub = (
    <span className="block font-mono text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
      <SlashBreaks text={path} />
    </span>
  );
  return (
    <td className={TD}>
      <span className="flex flex-wrap items-baseline gap-x-2">
        {label ? (href ? <h.Link href={href} className="hover:underline">{label}</h.Link> : label) : null}
        <StatusWord item={item} copy={h.copy} />
      </span>
      {label ? sub : href ? <h.Link href={href} className="hover:underline">{sub}</h.Link> : sub}
    </td>
  );
}

/** The code health table's number columns, in order. */
const FUNCTION_COLUMNS = [
  ["ccn", "ccn"],
  ["nloc", "lines"],
  ["importers", "importers"],
  ["changes_90d", "changes"],
] as const;

/** The columns at least one row has a number for; an all-empty column is left out. */
function functionColumns(items: FirstLookLivingItem[]) {
  return FUNCTION_COLUMNS.filter(([fact]) => items.some((i) => factNumber(i, fact) != null));
}

function FunctionTable({
  items,
  columns,
  h,
}: {
  items: FirstLookLivingItem[];
  columns: ReturnType<typeof functionColumns>;
  h: SectionHandlers;
}) {
  const t = h.copy.table;
  return (
    <div className="mt-1.5 overflow-x-auto">
      <table className="w-full border-collapse">
        <thead>
          <tr>
            <th className={TH}>{t.function}</th>
            {columns.map(([fact, label]) => (
              <th key={fact} className={cn(TH, "text-right")}>
                {t[label]}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {items.map((item) => {
            const symbol = item.locations[0]?.symbol ?? (item.title_facts.symbol as string | undefined);
            return (
              <tr key={item.id} id={item.id} data-status={item.status} className="scroll-mt-20 [break-inside:avoid]">
                <PathCell item={item} h={h} label={symbol ? <code className="font-mono">{symbol}</code> : t.wholeFile} />
                {columns.map(([fact]) => (
                  <td key={fact} className={cn(TD, NUM)}>
                    {num(factNumber(item, fact))}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** A path and one number per row, no heading row unless asked for. */
function CountTable({
  items,
  h,
  fact,
  head,
}: {
  items: FirstLookLivingItem[];
  h: SectionHandlers;
  fact: (item: FirstLookLivingItem) => number | null;
  head?: [string, string];
}) {
  return (
    <div className="mt-1.5 overflow-x-auto">
      <table className="w-full border-collapse">
        {head ? (
          <thead>
            <tr>
              <th className={TH}>{head[0]}</th>
              <th className={cn(TH, "text-right")}>{head[1]}</th>
            </tr>
          </thead>
        ) : null}
        <tbody>
          {items.map((item) => (
            <tr key={item.id} id={item.id} data-status={item.status} className="scroll-mt-20 [break-inside:avoid]">
              <PathCell item={item} h={h} />
              <td className={cn(TD, NUM)}>{num(fact(item))}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Intro({ text }: { text: string | undefined }) {
  return text ? <p className={cn("mb-1 mt-2.5 max-w-[70ch]", BODY)}>{inline(text)}</p> : null;
}

/**
 * "N more in the app", a control print drops; print says how much of the
 * section it shows instead, so a table never reads as complete when it is not.
 */
function MoreLink({ n, shown, href, h }: { n: number; shown: number; href: string | null; h: SectionHandlers }) {
  if (n <= 0) return null;
  return (
    <>
      {href ? (
        <h.Link
          href={href}
          className={cn(CONTROL, "mt-2.5 inline-block text-xs", ACTION_LINK)}
        >
          {h.copy.moreInApp(formatNumber(n))}
        </h.Link>
      ) : null}
      <p className="m-0 mt-2.5 hidden text-xs text-[var(--color-text-secondary)] print:block">
        {h.copy.showingOf(formatNumber(shown), formatNumber(shown + n))}
      </p>
    </>
  );
}

/** Whether a text gives this share as its own figure: "15.2%" does not state 5.2%. */
const statesShare = (text: string, pct: number) =>
  new RegExp(`(^|[^\\d.])${pct.toFixed(1).replace(".", "\\.")}%`).test(text);

/** The measured shares. A single share is left out when the intro states its figure. */
function Coverage({
  section,
  intro,
  copy,
}: {
  section: LivingSection;
  intro: string | undefined;
  copy: FirstLookCopy;
}) {
  const stats = [
    [section.facts.line_pct, copy.linesCovered],
    [section.facts.branch_pct, copy.branchesCovered],
  ].filter((s): s is [number, string] => typeof s[0] === "number");
  if (!stats.length || (stats.length === 1 && intro && statesShare(intro, stats[0]![0]))) return null;
  return (
    <div className="mt-3 flex flex-wrap gap-7">
      {stats.map(([pct, label]) => (
        <div key={label} className="grid">
          <span className="text-[22px] font-semibold tabular-nums">{pct.toFixed(1)}%</span>
          <span className="text-xs text-[var(--color-text-secondary)]">{label}</span>
          <span className="mt-1.5 h-1.5 w-[140px] overflow-hidden rounded-[3px] bg-[var(--color-bg-inset)]" aria-hidden>
            <i className="block h-full bg-[var(--color-progress-fill)]" style={{ width: `${Math.min(100, Math.max(0, pct))}%` }} />
          </span>
        </div>
      ))}
    </div>
  );
}

/** A section as its intro and a list of rows, capped (:func:`firstLookSectionCap`). */
function ItemList({
  section,
  resolved,
  intro,
  h,
  href,
}: {
  section: LivingSection;
  resolved: FirstLookLivingItem[];
  intro: string | undefined;
  h: SectionHandlers;
  href: string | null;
}) {
  const items = section.items;
  const cap = firstLookSectionCap(section.key);
  return (
    <>
      <Intro text={intro} />
      {items.length + resolved.length ? (
        <ul className="m-0 list-none p-0">
          {[...items.slice(0, cap), ...resolved].map((item) => (
            <ItemRow key={item.id} item={item} h={h} />
          ))}
        </ul>
      ) : null}
      <MoreLink n={items.length - cap} shown={Math.min(items.length, cap)} href={href} h={h} />
    </>
  );
}

/**
 * A section's rows, capped, then what the first look had here that is gone
 * now. "More in the app" counts only rows the app still has.
 */
function SectionBody({
  section,
  resolved,
  intro,
  h,
}: {
  section: LivingSection;
  resolved: FirstLookLivingItem[];
  intro: string | undefined;
  h: SectionHandlers;
}) {
  const items = section.items;
  /** The first `cap` rows of `list`, then the gone rows of the same kind. */
  const shown = (list: FirstLookLivingItem[], cap: number, gone = resolved) => [...list.slice(0, cap), ...gone];
  const href = sectionHref(section.key, h.hrefFor);
  switch (sectionLayout(section.key)) {
    case "functions": {
      const rows = shown(items, TABLE_ROWS.functions);
      const columns = functionColumns(rows);
      return (
        <>
          <Intro text={intro} />
          {!rows.length ? null : columns.length ? (
            <FunctionTable items={rows} columns={columns} h={h} />
          ) : (
            // No row has the numbers (an index from before they were recorded): the prose rows say it.
            <ul className="m-0 list-none p-0">
              {rows.map((item) => (
                <ItemRow key={item.id} item={item} h={h} />
              ))}
            </ul>
          )}
          <MoreLink
            n={items.length - TABLE_ROWS.functions}
            shown={Math.min(items.length, TABLE_ROWS.functions)}
            href={href}
            h={h}
          />
        </>
      );
    }
    case "dead_code": {
      const isFile = (i: FirstLookLivingItem) => i.rule === "unreachable_file";
      const files = items.filter(isFile);
      const exports = items.filter((i) => !isFile(i));
      const cap = TABLE_ROWS.dead_code;
      const fileRows = shown(files, cap, resolved.filter(isFile));
      const exportRows = shown(exports, cap, resolved.filter((i) => !isFile(i)));
      return (
        <>
          <Intro text={intro} />
          <div className="grid gap-x-10 md:grid-cols-2">
            {fileRows.length ? <CountTable items={fileRows} h={h} fact={(i) => factNumber(i, "lines")} /> : null}
            {exportRows.length ? <CountTable items={exportRows} h={h} fact={(i) => factNumber(i, "symbols")} /> : null}
          </div>
          <MoreLink
            n={items.length - Math.min(files.length, cap) - Math.min(exports.length, cap)}
            shown={Math.min(files.length, cap) + Math.min(exports.length, cap)}
            href={href}
            h={h}
          />
        </>
      );
    }
    case "documents":
      return (
        <>
          <Intro text={intro} />
          {items.length + resolved.length ? (
            <CountTable
              items={shown(items, TABLE_ROWS.documents)}
              h={h}
              fact={(i) => factNumber(i, "references")}
              head={[h.copy.table.document, h.copy.table.broken]}
            />
          ) : null}
          <MoreLink
            n={items.length - TABLE_ROWS.documents}
            shown={Math.min(items.length, TABLE_ROWS.documents)}
            href={href}
            h={h}
          />
        </>
      );
    case "coverage":
      return (
        <>
          <Coverage section={section} intro={intro} copy={h.copy} />
          <ItemList section={section} resolved={resolved} intro={intro} h={h} href={href} />
        </>
      );
    default:
      return <ItemList section={section} resolved={resolved} intro={intro} h={h} href={href} />;
  }
}

/** One section: its icon, title and "Copy prompt", then its body. The strip and the intro carry its count. */
export function ReportSection({
  section,
  title,
  intro,
  resolved,
  h,
}: {
  section: LivingSection;
  title: string;
  intro: string | undefined;
  /** Items the first look had here that are gone now. */
  resolved: FirstLookLivingItem[];
  h: SectionHandlers;
}) {
  const open = section.items.some((i) => !isClosed(i));
  return (
    <div data-section={section.key} className="min-w-0">
      <PageSection
        id={section.key}
        icon={sectionIcon(section.key)}
        title={title}
        action={
          open && section.key !== "tests" ? (
            <SectionPromptButton copy={h.copy} label={title} onCopy={() => h.onSectionPrompt(section.key)} />
          ) : null
        }
      >
        <SectionBody section={section} resolved={resolved} intro={intro} h={h} />
      </PageSection>
    </div>
  );
}
