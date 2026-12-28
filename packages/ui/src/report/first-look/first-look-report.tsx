"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronLeft, EyeOff, HeartPulse, ListChecks, type LucideIcon } from "lucide-react";
import type { AgentPromptFlavor } from "@repowise-dev/types/agent-prompts";
import type {
  FirstLookLivingItem,
  FirstLookLivingReport,
  FirstLookMark,
} from "@repowise-dev/types/first-look";
import { cn } from "../../lib/cn";
import { formatCost, formatDate, formatNumber } from "../../lib/format";
import { healthMark } from "../../health/tokens";
import { renderActionTitle as inline } from "../../overview/next-actions";
import { SlashBreaks } from "../../shared/file-path";
import { ACTION_LINK } from "../../shared/link-styles";
import { Button } from "../../ui/button";
import { PageSection } from "../../workspace/page-section";
import { BODY, CONTROL, ShareMenu, copyLater, type ShareAction } from "./controls";
import { FIRST_LOOK_COPY_EN, type FirstLookCopy } from "./copy";
import { ASIDE, progress, resolvedBySection, startHereItems, stripValue, type Progress } from "./living";
import {
  ReportSection,
  sectionHref,
  sectionIcon,
  type FirstLookHrefFor,
  type LinkLike,
  type SectionHandlers,
} from "./sections";

/** What a prompt is for: one item, one section, or the whole report. */
export type FirstLookPromptTarget = { item: string } | { section: string } | null;

export interface FirstLookReportProps {
  /** The living report: rebuilt from the index, compared with the first look. */
  report: FirstLookLivingReport;
  hrefFor: FirstLookHrefFor;
  /**
   * The page for a section the report could not collect (`report.unavailable`).
   * Omitted, the section's route key goes through `hrefFor`; null leaves the
   * line without a link.
   */
  unavailableHref?: (section: string) => string | null;
  /** Where the top bar's back link goes. */
  overviewHref: string;
  /** The prompt for an item, a section, or the whole report (null). */
  loadPrompt: (target: FirstLookPromptTarget, flavor: AgentPromptFlavor) => Promise<string>;
  /** The flavor copied prompts are worded for. */
  promptFlavor?: AgentPromptFlavor;
  /** Writes a mark through the host; the host refreshes the report after. */
  onMark?: (item: FirstLookLivingItem, mark: FirstLookMark, reason: string | null) => Promise<void>;
  /** The Markdown export's URL; without it the menu leaves the entry out. */
  markdownHref?: string | null;
  /** The command that lists what changed since, where the host has a CLI. */
  sinceCommand?: string | null;
  canRewrite?: boolean;
  onRewrite?: () => void;
  rewriteCost?: number | null;
  rewriting?: boolean;
  copy?: FirstLookCopy;
  LinkComponent?: LinkLike;
}

function useToast(): [string | null, (message: string) => void] {
  const [message, setMessage] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );
  const show = useCallback((next: string) => {
    setMessage(next);
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => setMessage(null), 2200);
  }, []);
  return [message, show];
}

/** Saves *href* as a file; a failed download never navigates the page away. */
function saveAs(href: string, name: string): void {
  const a = document.createElement("a");
  a.href = href;
  a.download = name;
  a.click();
}

function download(name: string, text: string, type: string): void {
  const url = URL.createObjectURL(new Blob([text], { type }));
  saveAs(url, name);
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

type Text = (item: FirstLookLivingItem) => string;

/** An item's sentence: the report's prose, a resolved item's own, else its rule. */
function itemSentence(item: FirstLookLivingItem, items: Record<string, string> | undefined): string {
  return items?.[item.id] ?? (item as { text?: string | null }).text ?? item.rule;
}

function sectionTitle(key: string, titles: Record<string, string> | undefined, copy: FirstLookCopy): string {
  return titles?.[key] ?? copy.stripTitle[key] ?? key;
}

type MarkHandler = NonNullable<FirstLookReportProps["onMark"]>;

/** Runs the host's mark, and says why when it is refused. */
function reportMarkErrors(onMark: MarkHandler, show: (m: string) => void, fallback: string) {
  return (item: FirstLookLivingItem, mark: FirstLookMark, reason: string | null) => {
    onMark(item, mark, reason).catch((err: unknown) =>
      show(err instanceof Error && err.message ? err.message : fallback),
    );
  };
}

/** What each Share entry does. */
function shareActions({
  report,
  markdownHref,
  copyLink,
  copyReportPrompt,
  preview,
}: {
  report: FirstLookLivingReport;
  markdownHref: string | null | undefined;
  copyLink: () => void;
  copyReportPrompt: () => void;
  preview: () => void;
}): Partial<Record<ShareAction, (() => void) | undefined>> {
  return {
    link: copyLink,
    agent: copyReportPrompt,
    markdown: markdownHref ? () => saveAs(markdownHref, "repo-report.md") : undefined,
    pdf: () => window.print(),
    json: () => download("repo-report.json", `${JSON.stringify(report, null, 2)}\n`, "application/json"),
    preview,
  };
}

function ExportNote({ copy, onExit }: { copy: FirstLookCopy; onExit: () => void }) {
  return (
    <div className="flex flex-wrap items-center justify-center gap-2.5 bg-[var(--color-bg-inset)] p-2 text-xs print:hidden">
      {copy.exportNote}
      <Button size="sm" variant="secondary" onClick={onExit}>
        {copy.exitExport}
      </Button>
    </div>
  );
}

function TopBar({
  copy,
  Link,
  overviewHref,
  onHandToAgent,
  onShare,
  hasMarkdown,
}: {
  copy: FirstLookCopy;
  Link: LinkLike;
  overviewHref: string;
  onHandToAgent: () => void;
  onShare: (action: ShareAction) => void;
  hasMarkdown: boolean;
}) {
  return (
    <div className={cn(CONTROL, "flex flex-wrap items-center justify-between gap-x-6 gap-y-3")}>
      <Link
        href={overviewHref}
        className="flex items-center gap-1.5 rounded-sm text-xs text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
      >
        <ChevronLeft aria-hidden className="size-4" />
        {copy.back}
      </Link>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" onClick={onHandToAgent}>
          {copy.handToAgent}
        </Button>
        <ShareMenu copy={copy} onAction={onShare} hasMarkdown={hasMarkdown} />
      </div>
    </div>
  );
}

function Footer({
  report,
  copy,
  sinceCommand,
}: {
  report: FirstLookLivingReport;
  copy: FirstLookCopy;
  sinceCommand: string | null | undefined;
}) {
  const { stamp, repo } = report;
  const sha = (stamp.commit ?? "").slice(0, 7);
  // Read after mount: the server render has no location, and the page's own
  // address is the link a printed copy points back to.
  const [href, setHref] = useState<string | null>(null);
  useEffect(() => setHref(window.location.href.split("#")[0] ?? null), []);
  const provenance = [
    repo.name,
    sha ? (repo.branch ? `${repo.branch} @ ${sha}` : sha) : null,
    copy.generatedOn(formatDate(stamp.created_at)),
    href,
  ].filter(Boolean);
  return (
    <footer className="mt-[52px] flex flex-wrap gap-x-[18px] gap-y-1.5 border-t border-[var(--color-border-default)] pt-4 text-xs text-[var(--color-text-secondary)]">
      <span className="font-mono print:hidden">{copy.reportAt(sha)}</span>
      {sinceCommand ? (
        <span className="print:hidden">
          {copy.sinceThen} <code className="font-mono">{sinceCommand}</code>
        </span>
      ) : null}
      {/* Print only: where this copy came from, since paper has no page head to scroll back to. */}
      <span className="hidden font-mono [overflow-wrap:anywhere] print:block">{provenance.join(" · ")}</span>
    </footer>
  );
}

/**
 * The sections the report could not collect, each with core's reason, so an
 * absent section never reads as "nothing found". Nothing when all were read.
 */
function Unavailable({
  report,
  copy,
  title,
  href,
  Link,
}: {
  report: FirstLookLivingReport;
  copy: FirstLookCopy;
  title: (key: string) => string;
  href: (section: string) => string | null;
  Link: LinkLike;
}) {
  const entries = Object.entries(report.unavailable ?? {});
  if (!entries.length) return null;
  return (
    <PageSection icon={EyeOff} title={copy.notInReport}>
      <ul className="m-0 list-none p-0">
        {entries.map(([key, reason]) => {
          const name = title(key);
          const to = href(key);
          return (
            <li key={key} className="border-b border-[var(--color-border-default)] py-3">
              <h3 className="text-[15px] font-semibold leading-snug">{name}</h3>
              <p className={cn("mt-0.5", BODY)}>{reason}</p>
              {to ? (
                <Link href={to} className={cn(CONTROL, "mt-1 block w-fit text-xs", ACTION_LINK)}>
                  {copy.openSection(name)}
                </Link>
              ) : null}
            </li>
          );
        })}
      </ul>
    </PageSection>
  );
}

type Rewrite = { onRewrite: () => void; cost: number | null; running: boolean } | null;

/** "about $0.03", or "under $0.01" for a rewrite cheaper than a cent. */
function costText(cost: number, copy: FirstLookCopy): string {
  return cost < 0.01 ? copy.costUnder(formatCost(0.01)) : copy.approxCost(formatCost(cost));
}

/** Who wrote the wording, and the way to have the model write it again. */
function ProseSource({ report, copy, rewrite }: { report: FirstLookLivingReport; copy: FirstLookCopy; rewrite: Rewrite }) {
  const source = report.prose_source;
  const model = source.writer !== "template";
  const label = model ? copy.rewrite : copy.rewriteWithModel;
  return (
    <div className="flex flex-wrap items-center gap-x-1.5 text-xs text-[var(--color-text-secondary)]">
      <span title={model ? source.writer : undefined}>
        {model ? copy.wordingByModel(formatDate(source.written_at ?? report.stamp.created_at)) : copy.wordingTemplate}
        {model ? <span className="sr-only"> ({source.writer})</span> : null}
      </span>
      {rewrite ? (
        <>
          <span aria-hidden className={CONTROL}>
            ·
          </span>
          <button
            type="button"
            onClick={rewrite.onRewrite}
            disabled={rewrite.running}
            className={cn(CONTROL, "text-[var(--color-model)] hover:text-[var(--color-model-hover)] hover:underline disabled:opacity-60")}
          >
            {rewrite.running ? copy.writing : label}
            {rewrite.cost != null && !rewrite.running ? ` (${costText(rewrite.cost, copy)})` : null}
          </button>
        </>
      ) : null}
    </div>
  );
}

function Toast({ message }: { message: string | null }) {
  return (
    <div role="status" aria-live="polite">
      {message ? (
        <div className="fixed bottom-[calc(20px+env(safe-area-inset-bottom,0px))] left-1/2 z-20 max-w-[calc(100%-32px)] -translate-x-1/2 rounded-lg bg-[var(--color-action-primary)] px-3.5 py-2 text-xs text-[var(--color-text-on-action)] print:hidden">
          {message}
        </div>
      ) : null}
    </div>
  );
}

/**
 * The repo report: what the index finds now, measured against the first look.
 * Every sentence about the repository is `report.prose`, written in core; the
 * page lays it out and wires the host's prompts, marks and exports. Controls
 * carry `first-look-control`, so print and the export view drop all of them.
 */
export function FirstLookReport({
  report,
  hrefFor,
  unavailableHref,
  overviewHref,
  loadPrompt,
  promptFlavor = "generic",
  onMark,
  markdownHref,
  sinceCommand,
  canRewrite = false,
  onRewrite,
  rewriteCost,
  rewriting = false,
  copy = FIRST_LOOK_COPY_EN,
  LinkComponent,
}: FirstLookReportProps) {
  const Link: LinkLike = LinkComponent ?? "a";
  const [toast, showToast] = useToast();
  const [exporting, setExporting] = useState(false);
  const prose = report.prose;

  const copyPrompt = useCallback(
    (target: FirstLookPromptTarget) => {
      void copyLater(loadPrompt(target, promptFlavor)).then((ok) =>
        showToast(ok ? copy.copied : copy.copyFailed),
      );
    },
    [loadPrompt, promptFlavor, showToast, copy],
  );

  const itemText = prose.items;
  const text: Text = useCallback((item) => itemSentence(item, itemText), [itemText]);

  const handlers: SectionHandlers = {
    copy,
    hrefFor,
    Link,
    text,
    onItemPrompt: (item) => copyPrompt({ item: item.id }),
    onSectionPrompt: (section) => copyPrompt({ section }),
    onMark: onMark ? reportMarkErrors(onMark, showToast, copy.copyFailed) : undefined,
  };

  const share = shareActions({
    report,
    markdownHref,
    copyLink: () =>
      void copyLater(Promise.resolve(window.location.href)).then((ok) =>
        showToast(ok ? copy.copied : copy.copyFailed),
      ),
    copyReportPrompt: () => copyPrompt(null),
    preview: () => {
      setExporting(true);
      window.scrollTo(0, 0);
    },
  });

  const resolved = resolvedBySection(report);
  const title = (key: string) => sectionTitle(key, prose.titles, copy);
  const renderSection = (key: string) => {
    const s = report.sections.find((x) => x.key === key);
    return s ? (
      <ReportSection
        key={key}
        section={s}
        title={title(key)}
        intro={prose.sections?.[key]}
        resolved={resolved.get(key) ?? []}
        h={handlers}
      />
    ) : null;
  };
  const keys = report.sections.map((s) => s.key);
  const headline = prose.headline;
  // A section that opens with the headline already says it.
  const headlineSaid = headline && Object.values(prose.sections ?? {}).some((s) => s.includes(headline));

  return (
    <div
      data-export={exporting || undefined}
      className="text-[15px] leading-[1.55] text-[var(--color-text-primary)]"
    >
      <style>{"[data-export] .first-look-control{display:none!important}"}</style>
      {exporting ? <ExportNote copy={copy} onExit={() => setExporting(false)} /> : null}
      <main className="mx-auto max-w-[1280px] p-[var(--page-pad,1rem)]">
        <TopBar
          copy={copy}
          Link={Link}
          overviewHref={overviewHref}
          onHandToAgent={() => copyPrompt(null)}
          onShare={(action) => share[action]?.()}
          hasMarkdown={Boolean(markdownHref)}
        />
        <Header
          report={report}
          copy={copy}
          rewrite={canRewrite && onRewrite ? { onRewrite, cost: rewriteCost ?? null, running: rewriting } : null}
        />
        <Figures report={report} copy={copy} />
        {headline && !headlineSaid ? (
          <p className={cn("-mt-1 mb-6 max-w-[66ch]", BODY)}>
            {inline(headline)} <span className="text-[var(--color-text-tertiary)]">({copy.measured})</span>
          </p>
        ) : null}
        <div className="grid gap-x-12 gap-y-7 lg:grid-cols-[1.3fr_1fr]">
          <div className="flex min-w-0 flex-col gap-7">
            <StartHere report={report} copy={copy} text={text} />
            {keys.filter((key) => !ASIDE.has(key)).map(renderSection)}
          </div>
          <div className="flex min-w-0 flex-col gap-7">
            {keys.filter((key) => ASIDE.has(key)).map(renderSection)}
            <Unavailable
              report={report}
              copy={copy}
              title={title}
              href={unavailableHref ?? ((key) => sectionHref(key, hrefFor))}
              Link={Link}
            />
          </div>
        </div>
        <Footer report={report} copy={copy} sinceCommand={sinceCommand} />
      </main>
      <Toast message={toast} />
    </div>
  );
}

/** Resolved then acknowledged, as shares of every item; decorative, the counts beside it carry the meaning. */
export function ProgressBar({ p, className }: { p: Progress; className?: string }) {
  const share = (n: number) => `${p.total ? (n / p.total) * 100 : 0}%`;
  return (
    <span
      aria-hidden
      className={cn("flex h-1.5 w-[160px] flex-none overflow-hidden rounded-[3px] bg-[var(--color-bg-inset)]", className)}
    >
      <i className="block h-full bg-[var(--color-success)]" style={{ width: share(p.resolved) }} />
      <i className="block h-full bg-[var(--color-warning)]" style={{ width: share(p.acknowledged) }} />
    </span>
  );
}

/** "14 resolved · 3 acknowledged · 3 new since the first look". A zero acknowledged count is left out. */
export function ProgressLine({ p, copy, tail }: { p: Progress; copy: FirstLookCopy; tail?: string | undefined }) {
  return (
    <span className="tabular-nums">
      {formatNumber(p.resolved)} {copy.resolved}
      {p.acknowledged ? ` · ${formatNumber(p.acknowledged)} ${copy.acknowledged}` : ""}
      {` · ${formatNumber(p.added)} ${tail ?? copy.newSince}`}
    </span>
  );
}

/** A text's first sentence and the rest, which the header sets a step quieter. */
function splitLead(text: string): [string, string] {
  const m = /^([\s\S]+?[.!?])\s+(?=[\p{Lu}`])([\s\S]+)$/u.exec(text);
  return m ? [m[1]!, m[2]!] : [text, ""];
}

function Header({ report, copy, rewrite }: { report: FirstLookLivingReport; copy: FirstLookCopy; rewrite: Rewrite }) {
  const { repo, stamp } = report;
  const first = report.baseline?.stamp ?? null;
  const sha = (stamp.commit ?? "").slice(0, 7);
  const [lead, rest] = splitLead(report.prose?.summary ?? "");
  const facts = [
    sha ? (repo.branch ? `${repo.branch} @ ${sha}` : sha) : null,
    copy.writtenOn(formatDate(stamp.created_at)),
    repo.files != null ? copy.files(formatNumber(repo.files)) : null,
    first ? copy.firstLookOn(formatDate(first.created_at)) : null,
  ].filter(Boolean);
  return (
    <header className="mb-5 mt-5">
      <div className="text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
        {copy.eyebrow} · <h1 className="m-0 inline text-xs font-semibold text-[var(--color-text-primary)]">{repo.name}</h1>
        {facts.length ? ` · ${facts.join(" · ")}` : null}
      </div>
      {lead ? (
        <p className="m-0 mt-3 max-w-[36em] text-[22px] font-semibold leading-[1.3] [overflow-wrap:anywhere] [text-wrap:pretty]">
          {inline(lead)}
          {rest ? <span className="font-normal text-[var(--color-text-secondary)]"> {inline(rest)}</span> : null}
        </p>
      ) : null}
      <div className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-xs text-[var(--color-text-secondary)]">
        {first ? <ProgressLine p={progress(report)} copy={copy} /> : null}
        <ProseSource report={report} copy={copy} rewrite={rewrite} />
      </div>
    </header>
  );
}

/** One figure under its hairlines: the icon, the number, what it counts. */
function Figure({
  icon: Icon,
  title,
  value,
  unit,
  color,
}: {
  icon: LucideIcon;
  title: string;
  value: string;
  unit: string;
  color?: string | undefined;
}) {
  return (
    <span className="relative flex flex-col pl-8">
      <span className="text-xs text-[var(--color-text-secondary)]">
        <Icon aria-hidden className="absolute left-0 top-1 size-[22px] text-[var(--color-text-secondary)]" strokeWidth={1.75} />
        {title}
      </span>
      {/* Read after its title, seen above it. */}
      <span className="order-first text-[22px] font-semibold leading-tight tabular-nums" style={color ? { color } : undefined}>
        {value}
      </span>
      <span className="text-xs leading-[1.3] text-[var(--color-text-tertiary)]">{unit}</span>
    </span>
  );
}

function Figures({ report, copy }: { report: FirstLookLivingReport; copy: FirstLookCopy }) {
  if (!report.sections.length) return null;
  const score = report.repo.health?.score;
  const mark = score == null ? null : healthMark(score);
  return (
    <nav
      aria-label={copy.eyebrow}
      className="mb-6 grid grid-cols-2 gap-x-5 gap-y-4 border-y border-[var(--color-border-default)] py-3.5 sm:grid-cols-4 xl:[grid-template-columns:repeat(var(--n),minmax(0,1fr))]"
      style={{ ["--n" as string]: report.sections.length + (mark ? 1 : 0) }}
    >
      {mark ? (
        <Figure
          icon={HeartPulse}
          title={copy.healthTile}
          value={mark.value}
          unit={report.repo.health?.band_label || mark.label}
          color={mark.color}
        />
      ) : null}
      {report.sections.map((s) => (
        <a
          key={s.key}
          href={`#${s.key}`}
          className="rounded-sm hover:underline hover:underline-offset-[3px] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
        >
          <Figure
            icon={sectionIcon(s.key)}
            title={copy.stripTitle[s.key] ?? s.key}
            value={stripValue(s, copy.countOf)}
            unit={copy.stripUnit[s.key] ?? ""}
          />
        </a>
      ))}
    </nav>
  );
}

/** An item's first place, `path:line`, on its own quiet line. */
function ItemPlace({ item }: { item: FirstLookLivingItem }) {
  const loc = item.locations[0];
  if (!loc) return null;
  return (
    <span className="mt-1 block font-mono text-xs text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">
      <SlashBreaks text={loc.path} />
      {loc.line ? `:${loc.line}` : ""}
    </span>
  );
}

function StartHere({ report, copy, text }: { report: FirstLookLivingReport; copy: FirstLookCopy; text: Text }) {
  const top = startHereItems(report);
  if (!top.length) return null;
  return (
    <PageSection icon={ListChecks} title={copy.startHere}>
      <ol className="m-0 list-none p-0">
        {top.map((item) => {
          const Icon = sectionIcon(item.section);
          const sentence = text(item);
          const loc = item.locations[0];
          const named = loc && !loc.line && sentence.includes(loc.path);
          return (
            <li
              key={item.id}
              className="grid grid-cols-[18px_minmax(0,1fr)] gap-x-3 border-b border-[var(--color-border-default)] py-3"
            >
              <Icon aria-hidden className="mt-0.5 size-[18px] text-[var(--color-text-secondary)]" strokeWidth={1.75} />
              <div className="min-w-0 [overflow-wrap:anywhere]">
                <span className="font-medium">{inline(sentence)}</span>
                {named ? null : <ItemPlace item={item} />}
                <a href={`#${item.id}`} className={cn(CONTROL, "mt-1 block w-fit text-xs", ACTION_LINK)}>
                  {copy.stripTitle[item.section] ?? item.section}
                </a>
              </div>
            </li>
          );
        })}
      </ol>
    </PageSection>
  );
}
