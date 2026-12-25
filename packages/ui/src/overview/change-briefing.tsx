"use client";

/**
 * The body of the "What changed" card, for every host that serves a change
 * briefing. The host owns the window controls, the notes about what is still
 * being prepared, the data and the routes; this owns what the reader sees.
 *
 * A written briefing leads when there is one, with the measured facts behind
 * a disclosure. Without one: up to three stories (or the largest changes), what
 * might break per component, and everything else behind Explore.
 */

import * as React from "react";
import { ChevronRight } from "lucide-react";
import { cn } from "../lib/cn";
import { formatNumber } from "../lib/format";
import { ACTION_LINK } from "../shared/link-styles";
import { Skeleton } from "../ui/skeleton";
import {
  breakGroups,
  breakVerb,
  breaksLine,
  briefingEnglish,
  certaintyOf,
  changeTitle,
  componentName,
  neutralRef,
  qualifiedName,
  refFor,
  shapeText,
  signalsText,
  topChanges,
  type BreakGroup,
  type BreakRow,
  type Briefing,
  type BriefingChangeRef,
  type BriefingStory,
  type BriefingText,
  type TopChange,
} from "./change-briefing-model";

/** Where the card's links lead in this host. */
export interface BriefingLinks {
  /** A change's own page, at one interface row when `symbolId` is given; null when it has nowhere to go. */
  change: (id: string, symbolId?: string | null) => { href: string; external?: boolean } | null;
  file: (path: string) => string;
  /** The documentation of a component's directory, or null when it has none. */
  docs: (root: string | null | undefined) => string | null;
  /** The list of every change. */
  allChanges: string;
  /** A component on the map, and the map itself, where the host has one. */
  component?: ((component: string) => string) | undefined;
  map?: string | undefined;
  /** What this host's forge calls a change the server stored no ref for. */
  refLabel?: ((id: string) => string | null) | undefined;
}

/** What every part of the card reads: the briefing, its words and its links. */
export interface BriefingView {
  briefing: Briefing;
  links: BriefingLinks;
  text?: BriefingText | undefined;
  LinkComponent?: React.ElementType | undefined;
}

interface ProvidedView {
  briefing: Briefing;
  links: BriefingLinks;
  text: BriefingText;
  LinkComponent: React.ElementType;
}

const View = React.createContext<ProvidedView | null>(null);

export function useBriefingView(): ProvidedView {
  const view = React.useContext(View);
  if (!view) throw new Error("Briefing parts render inside a BriefingProvider");
  return view;
}

/** Gives the parts below their briefing; `ChangeBriefing` does it itself, a host using one part alone wraps it. */
export function BriefingProvider({
  briefing,
  links,
  text = briefingEnglish,
  LinkComponent = "a",
  children,
}: BriefingView & { children: React.ReactNode }) {
  const view = React.useMemo(() => ({ briefing, links, text, LinkComponent }), [briefing, links, text, LinkComponent]);
  return <View.Provider value={view}>{children}</View.Provider>;
}

const FOCUS = "rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";
const QUIET_LINK = cn(
  "text-[var(--color-text-secondary)] underline-offset-4 hover:text-[var(--color-text-primary)] hover:underline",
  FOCUS,
);
export const BRIEFING_LABEL = "m-0 font-mono text-[10px] font-normal uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]";
const WRAP = "min-w-0 [overflow-wrap:anywhere]";
const ROWS = "m-0 flex list-none flex-col p-0";
const HAIRLINE = "border-t border-[var(--color-border-default)]";

/** The measured body: stories first, then what might break, then the rest on request. */
export function MeasuredBriefing({ offer }: { offer?: React.ReactNode }) {
  const { briefing, text } = useBriefingView();
  return (
    <div className="flex max-w-[80ch] flex-col gap-6">
      {offer}
      <MainChanges />
      <section className="flex flex-col gap-2">
        <h3 className={BRIEFING_LABEL}>{text("mightBreakTitle")}</h3>
        <BriefingBreaks />
      </section>
      <Disclosure label={text("explore")} hint={<ExploreHint />} className={cn(HAIRLINE, "pt-3")}>
        <ComponentList />
        <ShapeOfTheCode />
        {/* Without stories it already stands open, under the largest changes. */}
        {!!briefing.stories?.length && <AllChangesLink />}
      </Disclosure>
    </div>
  );
}

/** Behind a written briefing: the changes and components it was written from. Its own rows already lead to breaks and shape. */
export function MeasuredFacts() {
  const { briefing, text } = useBriefingView();
  return (
    <Disclosure label={text("measuredFacts")} hint={<ExploreHint />}>
      <MainChanges />
      <ComponentList />
      {!!briefing.stories?.length && <AllChangesLink />}
    </Disclosure>
  );
}

/** A quiet row that opens in place. The label is the control's name; a heading never goes inside it. */
function Disclosure({
  label,
  hint,
  className,
  children,
}: {
  label: React.ReactNode;
  hint?: React.ReactNode;
  className?: string | undefined;
  children: React.ReactNode;
}) {
  return (
    <details className={className}>
      <summary
        className={cn(
          "flex w-fit max-w-full cursor-pointer list-none items-baseline gap-x-2 text-xs text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)] [&::-webkit-details-marker]:hidden",
          FOCUS,
        )}
      >
        <Chevron />
        <span className={WRAP}>
          {label}
          {hint != null && <span className="ml-2 tabular-nums text-[var(--color-text-tertiary)]">{hint}</span>}
        </span>
      </summary>
      <div className="flex flex-col gap-4 pb-1 pl-5 pt-3">{children}</div>
    </details>
  );
}

function Chevron() {
  return (
    <ChevronRight
      aria-hidden
      className="size-3 shrink-0 self-center text-[var(--color-text-tertiary)] transition-transform motion-reduce:transition-none [[open]>summary>&]:rotate-90"
    />
  );
}

const TOP_CHANGES = 3;
const ENTRY = cn(HAIRLINE, "py-3 first:border-t-0 first:pt-0 last:pb-0");
const ENTRY_TITLE = cn(WRAP, "m-0 text-[15px] font-medium leading-snug text-[var(--color-text-primary)]");
const ENTRY_WHY = cn(WRAP, "m-0 text-xs leading-relaxed tabular-nums text-[var(--color-text-secondary)]");

/** The stories, or the window's largest changes when it has none, in the same shape. */
function MainChanges() {
  const { briefing } = useBriefingView();
  return briefing.stories?.length ? <Stories stories={briefing.stories} /> : <LargestChanges />;
}

function Stories({ stories }: { stories: BriefingStory[] }) {
  const { text } = useBriefingView();
  return (
    <section className="flex flex-col gap-2">
      <h3 className={BRIEFING_LABEL}>{text("mainChanges")}</h3>
      <ul className={ROWS}>
        {stories.map((story) => (
          <li key={story.changes[0]?.id ?? story.title} className={ENTRY}>
            <Story story={story} />
          </li>
        ))}
      </ul>
    </section>
  );
}

function LargestChanges() {
  const { briefing, text } = useBriefingView();
  if (!briefing.window.changes) return null;
  const top = topChanges(briefing, TOP_CHANGES);
  if (!top.length) return <AllChangesLink />;
  return (
    <section className="flex flex-col gap-3">
      <h3 className={BRIEFING_LABEL}>{text("mainChanges")}</h3>
      <ul className={ROWS}>
        {top.map((entry) => (
          <li key={entry.change.id} className={cn(ENTRY, "flex flex-col gap-1")}>
            <p className={ENTRY_TITLE}>
              <ChangeLink change={entry.change} className="text-[var(--color-text-primary)]" />
            </p>
            <ChangeSize {...entry} />
          </li>
        ))}
      </ul>
      <AllChangesLink />
    </section>
  );
}

/** How large a change was and where. Where the window touched one component, its name says nothing. */
function ChangeSize({ theme, lines }: TopChange) {
  const { briefing, text } = useBriefingView();
  const name = briefing.window.components_touched > 1 ? componentName(theme, text) : "";
  const size = name ? text("changeSize", { count: lines, name }) : text("signals.lines", { count: lines });
  const line = lines > 0 ? size : name;
  return line ? <p className={ENTRY_WHY}>{line}</p> : null;
}

function Story({ story }: { story: BriefingStory }) {
  const { links, text, LinkComponent } = useBriefingView();
  const listed = story.changes.length;
  const { paths } = story;
  return (
    <div className="flex flex-col gap-1">
      <p className={ENTRY_TITLE}>{story.title}</p>
      {story.why && <p className={ENTRY_WHY}>{story.why}</p>}
      {listed > 0 && (
        <Disclosure label={text("storyChanges", { count: story.change_count })}>
          <ChangeRows changes={story.changes} />
          {paths.length > 0 && (
            <p className={cn(WRAP, "m-0 flex flex-wrap gap-x-3 gap-y-1 text-xs text-[var(--color-text-secondary)]")}>
              <span className="text-[var(--color-text-tertiary)]">{text("storyFiles")}</span>
              {paths.map((path) => {
                // The server names directories here, so they open their documentation, not a file page.
                const docs = links.docs(path);
                return docs ? (
                  <LinkComponent key={path} href={docs} className={cn(ACTION_LINK, FOCUS, WRAP, "font-mono")}>
                    {path}
                  </LinkComponent>
                ) : (
                  <span key={path} className={cn(WRAP, "font-mono")}>
                    {path}
                  </span>
                );
              })}
            </p>
          )}
          <Unlisted shown={listed} total={story.change_count} link />
        </Disclosure>
      )}
    </div>
  );
}

/** For a capped list: how much of it is here, with the way to the rest where none stands nearby. */
function Unlisted({ shown, total, link }: { shown: number; total: number; link?: boolean }) {
  const { text } = useBriefingView();
  if (shown >= total) return null;
  return (
    <p className="m-0 flex flex-wrap gap-x-2 text-xs text-[var(--color-text-tertiary)]">
      {text("listedOf", { shown: formatNumber(shown), total: formatNumber(total) })} {link && <AllChangesLink />}
    </p>
  );
}

function AllChangesLink() {
  const { links, text, LinkComponent } = useBriefingView();
  return (
    <LinkComponent href={links.allChanges} className={cn(QUIET_LINK, "self-start text-xs")}>
      {text("seeAllChanges")} <span aria-hidden>→</span>
    </LinkComponent>
  );
}

/** A change's page or its forge, or its words alone when it has nowhere to go. */
function ToChange({
  id,
  symbolId,
  className,
  children,
}: {
  id: string | undefined;
  symbolId?: string | null | undefined;
  className?: string;
  children: React.ReactNode;
}) {
  const { links, LinkComponent } = useBriefingView();
  const to = id ? links.change(id, symbolId) : null;
  if (!to) return <span className={className}>{children}</span>;
  const linked = cn(className, "underline-offset-4 hover:underline", FOCUS);
  return to.external ? (
    <a href={to.href} target="_blank" rel="noopener noreferrer" className={linked}>
      {children}
    </a>
  ) : (
    <LinkComponent href={to.href} className={linked}>
      {children}
    </LinkComponent>
  );
}

function useRefLabel() {
  const { briefing, links } = useBriefingView();
  return (id: string, stored?: string | null) => stored ?? refFor(briefing, id) ?? links.refLabel?.(id) ?? null;
}

const REF = "font-mono text-[0.78em] text-[var(--color-text-tertiary)]";

/**
 * One change by its forge ref. One the server stored no ref for is the host's
 * name for it, else "PR 12", unlinked: a link would read as verified.
 */
export function ChangeRef({ id, stored }: { id: string; stored?: string | null | undefined }) {
  const { briefing } = useBriefingView();
  const label = useRefLabel()(id, stored);
  if (!stored && !refFor(briefing, id)) return <span className={REF}>{label ?? neutralRef(id)}</span>;
  return (
    <ToChange id={id} className={cn(REF, "hover:text-[var(--color-text-primary)]")}>
      {label}
    </ToChange>
  );
}

function ChangeLink({ change, className }: { change: BriefingChangeRef; className?: string }) {
  const label = useRefLabel()(change.id, change.ref);
  return (
    <ToChange id={change.id} className={className ?? "hover:text-[var(--color-text-primary)]"}>
      {changeTitle(change)}
      {label ? <span className={cn(REF, "ml-1.5")}>{label}</span> : null}
    </ToChange>
  );
}

/** Changes one per line, each to its own page. */
export function ChangeRows({ changes }: { changes: readonly BriefingChangeRef[] }) {
  return (
    <ul className={cn(ROWS, "gap-1 text-xs text-[var(--color-text-secondary)]")}>
      {changes.map((change) => (
        <li key={change.id} className={WRAP}>
          <ChangeLink change={change} />
        </li>
      ))}
    </ul>
  );
}

const SHOWN_GROUPS = 4;

/** What might break: the count with how much was checked, then one row per component, opening on its declarations. */
export function BriefingBreaks() {
  const { briefing, text } = useBriefingView();
  const groups = breakGroups(briefing);
  // One row more than fits is not worth a fold.
  const cut = groups.length > SHOWN_GROUPS + 1 ? SHOWN_GROUPS : groups.length;
  const rows = (from: BreakGroup[]) => (
    <ul className={ROWS}>
      {from.map((group) => (
        <li key={group.component ?? ""} className={HAIRLINE}>
          <BreakGroupRow group={group} />
        </li>
      ))}
    </ul>
  );
  return (
    <div className="flex flex-col gap-2">
      <p className="m-0 text-xs leading-relaxed text-[var(--color-text-secondary)]">{breaksLine(briefing, text)}</p>
      {groups.length > 0 && rows(groups.slice(0, cut))}
      {cut < groups.length && (
        <Disclosure label={text("breakMoreGroups", { count: groups.length - cut })}>{rows(groups.slice(cut))}</Disclosure>
      )}
    </div>
  );
}

function BreakGroupRow({ group }: { group: BreakGroup }) {
  const { text } = useBriefingView();
  const name = (
    <>
      <span className={cn(WRAP, "text-[var(--color-text-primary)]")}>{group.name ?? text("breakGroupOther")}</span>
      <span className="ml-auto pl-3 font-mono tabular-nums text-[var(--color-text-tertiary)]">{formatNumber(group.count)}</span>
    </>
  );
  // Counted, but none of its rows are in the capped list: nothing to open.
  if (!group.rows.length) return <p className="m-0 flex items-baseline gap-x-2 py-2 pl-5 text-xs">{name}</p>;
  return (
    <details>
      <summary className={cn("flex cursor-pointer list-none items-baseline gap-x-2 py-2 text-xs hover:underline hover:decoration-[var(--color-border-hover)] hover:underline-offset-4 [&::-webkit-details-marker]:hidden", FOCUS)}>
        <Chevron />
        {name}
      </summary>
      <div className="flex flex-col gap-2 pb-3 pl-5">
        <BreakRows rows={group.rows} />
        <Unlisted shown={group.rows.length} total={group.count} link />
      </div>
    </details>
  );
}

/** Declarations the window removed or changed incompatibly, each with its change and its file. */
export function BreakRows({ rows }: { rows: readonly BreakRow[] }) {
  return (
    <ul className={cn(ROWS, "gap-1 text-xs text-[var(--color-text-secondary)]")}>
      {rows.map((row, i) => (
        <BreakItem key={`${row.change_id}-${row.path}-${row.symbol}-${i}`} row={row} />
      ))}
    </ul>
  );
}

function BreakItem({ row }: { row: BreakRow }) {
  const { links, text, LinkComponent } = useBriefingView();
  return (
    <li className={WRAP}>
      <ToChange id={row.change_id} symbolId={row.symbol_id} className="font-mono text-[var(--color-text-primary)]">
        {qualifiedName(row)}
      </ToChange>{" "}
      {breakVerb(row, text)}{" "}
      {row.path ? (
        <LinkComponent href={links.file(row.path)} className={cn(ACTION_LINK, FOCUS, "font-mono")}>
          {row.path}
        </LinkComponent>
      ) : null}
      {row.reason ? `: ${row.reason.replace(/`/g, "")}` : null}
      {certaintyOf(row) === "uncertain" && (
        <span title={text("uncertainHint")} className="ml-1.5 text-[var(--color-text-tertiary)]">
          ({text("uncertain")})
        </span>
      )}{" "}
      {row.change_id ? <ChangeRef id={row.change_id} stored={row.ref} /> : null}
    </li>
  );
}

function ExploreHint() {
  const { briefing, text } = useBriefingView();
  const shown = briefing.themes.length;
  const total = briefing.window.components_touched;
  // Only a cut list needs saying.
  if (!shown || shown >= total) return null;
  return text("exploreHint", { shown: formatNumber(shown), total: formatNumber(total) });
}

/** The components that changed most: their counts in words and their top changes. */
function ComponentList() {
  const { briefing, links, text, LinkComponent } = useBriefingView();
  if (!briefing.themes.length) return null;
  return (
    <ul className={cn(ROWS, "gap-4")}>
      {briefing.themes.map((theme) => {
        const name = componentName(theme, text);
        const docs = links.docs(theme.root);
        const door = links.component?.(theme.component) ?? docs;
        return (
          <li key={theme.component} className="flex flex-col gap-1">
            <p className={cn(WRAP, "m-0 flex flex-wrap items-baseline gap-x-2 text-sm")}>
              {door ? (
                <LinkComponent
                  href={door}
                  title={links.component ? text("onMap", { name }) : undefined}
                  className={cn("font-medium text-[var(--color-text-primary)] underline-offset-4 hover:underline", FOCUS)}
                >
                  {name}
                </LinkComponent>
              ) : (
                <span className="font-medium text-[var(--color-text-primary)]">{name}</span>
              )}
              {docs && docs !== door && (
                <LinkComponent href={docs} className={cn(QUIET_LINK, "text-xs")}>
                  {text("wiki")}
                </LinkComponent>
              )}
            </p>
            <p className="m-0 text-xs tabular-nums text-[var(--color-text-tertiary)]">{signalsText(theme.signals, text)}</p>
            <ChangeRows changes={theme.changes} />
            <Unlisted shown={theme.changes.length} total={theme.changes.length + (theme.more_changes ?? 0)} />
          </li>
        );
      })}
    </ul>
  );
}

function ShapeOfTheCode() {
  const { briefing, text } = useBriefingView();
  return (
    <section className="flex flex-col gap-1">
      <h3 className={BRIEFING_LABEL}>{text("shapeTitle")}</h3>
      <p className="m-0 text-xs tabular-nums leading-relaxed text-[var(--color-text-secondary)]">{shapeText(briefing, text)}</p>
    </section>
  );
}

/** The card's shape while its first briefing loads; the host says so in words. */
export function ChangeBriefingSkeleton() {
  return (
    <div aria-hidden className="flex max-w-[80ch] flex-col gap-4">
      {["w-3/5", "w-1/2", "w-2/3"].map((width) => (
        <div key={width} className="flex flex-col gap-2">
          <Skeleton className={cn("h-4", width)} />
          <Skeleton className="h-3 w-2/5" />
        </div>
      ))}
    </div>
  );
}
