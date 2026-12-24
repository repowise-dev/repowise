"use client";

/**
 * The panel of one part: what it is, where it lives, who calls it, what it
 * calls, the data and queues it shares, and what a change to it or a request
 * from it reaches. A row opens to its routes with file and line. Every empty
 * answer says what was not seen, because a missing link is a gap in what was
 * read, not a fact about the system.
 */

import { useMemo, useState, type ReactNode } from "react";
import type { ExtractionDiagnostics, SystemGraph } from "@repowise-dev/types/workspace";
import { ChevronRight, X } from "lucide-react";
import { AiPromptButton } from "../../health/ai-prompt-button";
import { cn } from "../../lib/cn";
import { Button } from "../../ui/button";
import { Evidence, FileLink, type EvidenceHost } from "./evidence-rows";
import type { DeclaredPackage } from "./declared";
import { dataWords, linkWords, otherWords, providesWords, topicGaps, traceWords } from "./link-words";
import { MICRO_LABEL, NODE_ICON, NOTE, TEXT_LINK } from "./map-styles";
import { nodeKind } from "./node-kinds";
import type { SystemPageCopy } from "./page-copy";
import { buildPartPrompt } from "./part-prompt";
import { serviceDiagnostics, serviceResolver } from "./system-map-model";
import { RUN_ROLES, nameList, questionsFor, type AnswerRow, type PartAnswers, type SystemPart, type SystemView } from "./system-view";
import type { Trace, TraceMode } from "./trace";
import type { Impact, LoadImpact } from "./use-impact";

/** Rows a section lists before "Show more". */
const COLUMN_ROWS = 10;

/** What the host supplies: its loaders, its routes and the diagnostics it fetched. */
export interface SystemPageHost extends EvidenceHost {
  loadImpact?: LoadImpact | undefined;
  diagnostics?: ExtractionDiagnostics | null | undefined;
  repoHref?: ((repo: string) => string | null) | undefined;
  /** The code of one part in its own repository's pages. */
  partHref?: ((repo: string, path: string | null) => string | null) | undefined;
}

/** Why calls matched nothing, the most common reason first. */
function reasonList(byReason: Record<string, number>, copy: SystemPageCopy): string {
  return Object.entries(byReason)
    .sort((a, b) => b[1] - a[1])
    .map(([reason, n]) => copy.unmatchedReason(reason, n))
    .join(", ");
}

export interface SystemAnswersProps extends SystemPageHost {
  part: SystemPart;
  view: SystemView;
  graph: SystemGraph;
  answers: PartAnswers;
  impact: Impact;
  /** What could not be read in the part's repository, one sentence each. */
  unread: readonly string[];
  /** The trace the reader asked for, listed here as well as on the map. */
  tracing: { mode: TraceMode; trace: Trace } | null;
  onTrace: (mode: TraceMode) => void;
  /** The partner whose evidence the URL opened. */
  openWith: string | null;
  onOpenWith: (partner: string | null) => void;
  onShow: (part: string) => void;
  onClear: () => void;
  /** Beside the map it is one narrow column; on its own it uses the width. */
  narrow: boolean;
  copy: SystemPageCopy;
}

/** The rows a link to a part and its partner opens: its run-time links, else what else joins them. */
function rowsWith(answers: PartAnswers, partner: string | null): string[] {
  if (!partner) return [];
  const all = [answers.calledBy, answers.calls, answers.data, answers.outside, answers.others].flat().filter((r) => r.partner === partner);
  const run = all.filter((r) => RUN_ROLES.includes(r.link.role));
  return (run.length ? run : all).map((r) => r.link.id);
}

/** The open rows. The URL names a partner, not a row, so a partner it opens opens each of its rows. */
function useOpenRows(answers: PartAnswers, openWith: string | null, onOpenWith: SystemAnswersProps["onOpenWith"]) {
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set(rowsWith(answers, openWith)));
  const [seen, setSeen] = useState(openWith);
  if (seen !== openWith) {
    setSeen(openWith);
    const rows = rowsWith(answers, openWith);
    if (!rows.some((id) => open.has(id))) setOpen(new Set([...open, ...rows]));
  }
  const toggle = ({ link, partner }: AnswerRow) => {
    const next = new Set(open);
    if (!next.delete(link.id)) next.add(link.id);
    setOpen(next);
    onOpenWith(next.has(link.id) ? partner : null);
  };
  return { open, toggle };
}

export function SystemAnswers(props: SystemAnswersProps) {
  const { part, view, graph, copy, answers, openWith, narrow, tracing } = props;
  const { open, toggle } = useOpenRows(answers, openWith, props.onOpenWith);
  // Known per service, so only the first program of a service says it.
  const speaks = part.service !== null && view.byService.get(part.service)?.[0]?.id === part.id;
  const unmatched = useMemo(
    () => serviceDiagnostics(props.diagnostics ?? graph.diagnostics, part.service ?? "", serviceResolver(graph)),
    [props.diagnostics, graph, part.service],
  );
  const asks = questionsFor(part.kind);
  const declared = view.declared.get(part.id);
  const gaps = topicGaps(part, answers.data, copy);
  const column = (title: string, list: AnswerRow[], empty: string, words: (row: AnswerRow) => string, children?: ReactNode) => (
    <Column
      title={title}
      empty={empty}
      copy={copy}
      reach={list.findIndex((r) => r.partner === openWith)}
      rows={list.map((row) => (
        <LinkRow key={row.link.id} {...props} row={row} caption={words(row)} open={open.has(row.link.id)} onToggle={() => toggle(row)} />
      ))}
    >
      {children}
    </Column>
  );
  const links = (r: AnswerRow) => linkWords(r.link, copy);
  const none = (said: string) => (props.unread.length ? `${said} ${copy.mayBeMissing}` : said);

  return (
    <div className="flex flex-col gap-5">
      <PartHeader {...props} />
      <NotRead {...props} />
      <div className={cn("grid grid-cols-1 gap-x-8 gap-y-5", !narrow && "sm:grid-cols-2 lg:grid-cols-3")}>
        {tracing && <Reached {...props} tracing={tracing} />}
        {asks.calledBy && column(copy.colCalledBy, answers.calledBy, none(copy.calledByNone), links)}
        {asks.calls &&
          column(
            copy.colCalls,
            answers.calls,
            none(answers.outside.length ? copy.callsNoneInside : copy.callsNone),
            links,
            speaks && unmatched.unmatched > 0 && <p className={NOTE}>{copy.unmatchedCalls(unmatched.unmatched, reasonList(unmatched.unmatchedByReason, copy))}</p>,
          )}
        {asks.data &&
          column(
            copy.colData,
            answers.data,
            gaps.length ? "" : none(copy.dataNone),
            (r) => dataWords(r.link, part.id, copy),
            gaps.map((gap) => (
              <p key={gap} className={NOTE}>
                {gap}
              </p>
            )),
          )}
        {answers.outside.length > 0 && column(copy.colOutside, answers.outside, "", links)}
        {declared && <Declared title={copy.colDeclares} lede={copy.directOnly} list={declared.declares} {...props} />}
        {declared && <Declared title={copy.colDeclaredBy} list={declared.declaredBy} {...props} />}
        {answers.others.length > 0 && column(copy.colOthers, answers.others, "", (r) => otherWords(r.link, part.id, copy))}
      </div>
    </div>
  );
}

/** The real hosts behind one company. */
const hostNames = (run: SystemPart["run"]) => run?.hosts.map((h) => h.name).join(", ");

function PartHeader(props: SystemAnswersProps) {
  const { part, copy, fileHref, LinkComponent, onClear } = props;
  const Icon = nodeKind(part.kind).icon;
  // A repository that is one part already gives its name in the heading.
  const where = part.path ? [part.repo, part.path].filter(Boolean).join("/") : part.repo !== part.name && part.repo;
  const { run } = part;
  const declared = props.view.declared.get(part.id);
  const built = declared?.manifests.length ? declared : null;
  const facts = [copy.kind(part.kind), run?.what !== part.name && run?.what, providesWords(part, copy), run?.deployed && copy.deployed, run?.noDeployFile && copy.noDeployFile].filter(Boolean);
  return (
    <header className="flex flex-col gap-2.5">
      <div className="flex items-start gap-3">
        <Icon {...NODE_ICON} size={28} aria-hidden className="mt-0.5 shrink-0 text-[var(--color-text-primary)]" />
        <div className="min-w-0 flex-1">
          <h2 tabIndex={-1} className="m-0 text-lg font-semibold leading-snug text-[var(--color-text-primary)] outline-none [overflow-wrap:anywhere]">
            {part.name}
          </h2>
          <p className="m-0 text-xs leading-relaxed text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">{facts.join(" · ")}</p>
          {run && run.hosts.length > 0 && <p className="m-0 font-mono text-xs leading-relaxed text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">{hostNames(run)}</p>}
          {where && <p className="m-0 font-mono text-xs leading-relaxed text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">{where}</p>}
        </div>
        <button
          type="button"
          onClick={onClear}
          aria-label={copy.clear}
          title={copy.clear}
          className="-mr-1 inline-flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-md text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-wash-hover)] hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] pointer-coarse:h-10 pointer-coarse:w-10"
        >
          <X size={16} aria-hidden />
        </button>
      </div>
      {part.kind !== "unplaced" && <Actions {...props} />}
      <Ways {...props} />
      {built && (
        <p className={NOTE}>
          {copy.builtFrom}{" "}
          {built.manifests.map((file, i) => (
            <span key={file}>
              {i > 0 && ", "}
              <FileLink end={{ says: "", repo: built.repo, file }} name={file} fileHref={fileHref} LinkComponent={LinkComponent} />
            </span>
          ))}
        </p>
      )}
      {run && run.libraries.length > 0 && <p className={NOTE}>{copy.ships(run.libraries.map((l) => l.name).join(", "))}</p>}
      {run?.evidence[0] && (
        <p className={NOTE}>
          {copy.readFrom} <FileLink end={{ ...run.evidence[0], says: "" }} fileHref={fileHref} LinkComponent={LinkComponent} />: {run.evidence[0].says}
        </p>
      )}
    </header>
  );
}

/** What was not read next to the part, so that an empty list is not taken for an answer. */
function NotRead({ part, unread, copy }: SystemAnswersProps) {
  if (!unread.length) return null;
  return (
    <details className={cn(NOTE, "-my-1")}>
      <summary className="w-fit cursor-pointer rounded-sm hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]">{copy.notRead(part.repo!)}</summary>
      <ul className="m-0 mt-1 list-none p-0 pl-4">
        {unread.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
    </details>
  );
}

function Actions({ part, view, answers, impact, unread, tracing, onTrace, copy }: SystemAnswersProps) {
  const act = (mode: TraceMode) => ({ "aria-pressed": tracing?.mode === mode, onClick: () => onTrace(mode) });
  return (
    <div className="flex flex-wrap gap-2">
      <Button size="sm" className="h-8 rounded-md" {...act("change")}>
        {copy.whatIf}
      </Button>
      <Button size="sm" variant="ghost" className="h-8 rounded-md bg-[var(--color-bg-wash)] text-[var(--color-text-primary)] hover:bg-[var(--color-bg-wash-hover)]" {...act("request")}>
        {copy.followRequest}
      </Button>
      <AiPromptButton
        variant="ghost"
        className="h-8"
        label={copy.copyPrompt}
        copiedLabel={copy.promptCopied}
        failedLabel={copy.promptFailed}
        copyText={() => buildPartPrompt({ part, view, answers, impact, unread })}
      />
    </div>
  );
}

/** The ways into the pages of the part's own repository. */
function Ways({ part, repoHref, partHref, LinkComponent, copy }: SystemAnswersProps) {
  const A = LinkComponent ?? "a";
  const { repo, path } = part;
  const ways = repo ? [{ href: repoHref?.(repo), label: copy.openRepo }, { href: partHref?.(repo, path), label: copy.openCode }].filter((w) => w.href) : [];
  if (!ways.length) return null;
  return (
    <p className="m-0 flex flex-wrap gap-x-4 gap-y-1 text-xs">
      {ways.map(({ href, label }) => (
        <A key={label} href={href} className={TEXT_LINK}>
          {label}
        </A>
      ))}
    </p>
  );
}

interface ColumnProps {
  title: string;
  rows: ReactNode[];
  /** Said when there are no rows. */
  empty: string;
  /** Said above the rows. */
  lede?: string;
  copy: SystemPageCopy;
  /** Row that must be on screen, or -1. */
  reach?: number;
  children?: ReactNode;
}

function Column({ title, rows, empty, lede, copy, reach = -1, children }: ColumnProps) {
  const [chosen, setAll] = useState<boolean | null>(null);
  const all = chosen ?? reach >= COLUMN_ROWS;
  const hidden = rows.length - COLUMN_ROWS;
  const said = rows.length > 0 ? lede : empty;
  return (
    <section aria-label={title} className="flex min-w-0 flex-col gap-1">
      <h3 className={cn(MICRO_LABEL, "m-0")}>{title}</h3>
      {said && <p className={cn(NOTE, "m-0")}>{said}</p>}
      {rows.length > 0 && <ul className="m-0 list-none divide-y divide-[var(--color-border-default)] p-0">{all ? rows : rows.slice(0, COLUMN_ROWS)}</ul>}
      {hidden > 0 && (
        <button type="button" onClick={() => setAll(!all)} className={cn(TEXT_LINK, "self-start text-xs")}>
          {all ? copy.showFewer : copy.showMore(hidden)}
        </button>
      )}
      {children}
    </section>
  );
}

const ROW =
  "group flex w-full cursor-pointer items-start gap-2 rounded-sm py-2 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";

/** A part's icon and name with what is said about it; a long name wraps and is never cut. */
function RowText({ kind, name, caption, below }: { kind: string; name: string; caption: string; below?: string | undefined }) {
  const Icon = nodeKind(kind).icon;
  return (
    <>
      <Icon {...NODE_ICON} size={16} aria-hidden className="mt-0.5 shrink-0 text-[var(--color-text-secondary)]" />
      <span className="flex min-w-0 flex-1 flex-wrap items-baseline justify-between gap-x-3">
        <span className="text-[15px] leading-snug text-[var(--color-text-primary)] underline-offset-2 [overflow-wrap:anywhere] group-hover:underline">{name}</span>
        <span className="text-xs text-[var(--color-text-secondary)]">{caption}</span>
        {below && <span className="w-full font-mono text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">{below}</span>}
      </span>
    </>
  );
}

interface LinkRowProps extends SystemAnswersProps {
  row: AnswerRow;
  caption: string;
  open: boolean;
  onToggle: () => void;
}

function LinkRow({ row, caption, open, onToggle, ...props }: LinkRowProps) {
  const { view, copy, onShow } = props;
  const { label, kind, run } = view.byId.get(row.partner)!;
  return (
    <li>
      <button type="button" aria-expanded={open} onClick={onToggle} className={ROW}>
        <RowText kind={kind} name={label} caption={caption} below={hostNames(run)} />
        <ChevronRight size={14} aria-hidden className={cn("mt-1 shrink-0 text-[var(--color-text-tertiary)] transition-transform", open && "rotate-90")} />
      </button>
      {open && (
        <div className="flex flex-col gap-2 pb-3">
          {row.link.facts.map((fact) => (
            <Evidence key={fact.id} fact={fact} {...props} />
          ))}
          <button type="button" onClick={() => onShow(row.partner)} className={cn(TEXT_LINK, "self-start text-left text-xs [overflow-wrap:anywhere]")}>
            {copy.showPart(label)}
          </button>
        </div>
      )}
    </li>
  );
}

/** Packages a manifest names, to or from the part. One that is no part here is a name only. */
function Declared({ title, lede, list, copy, view, onShow }: SystemAnswersProps & { title: string; lede?: string; list: readonly DeclaredPackage[] }) {
  if (!list.length) return null;
  const rows = list.map(({ name, folder, part }, i) => {
    const text = <RowText kind={(part && view.byId.get(part)?.kind) || "library"} name={name} caption={folder || copy.repoRoot} />;
    return (
      <li key={`${name}#${i}`} className={part ? undefined : "flex items-start gap-2 py-2"}>
        {part ? (
          <button type="button" onClick={() => onShow(part)} className={ROW}>
            {text}
          </button>
        ) : (
          text
        )}
      </li>
    );
  });
  return <Column title={title} empty="" {...(lede ? { lede } : {})} copy={copy} rows={rows} />;
}

/** What a trace reaches, as a list: the same steps the map numbers. */
function Reached({ tracing: { mode, trace }, answers, impact, view, copy, onShow }: SystemAnswersProps & { tracing: NonNullable<SystemAnswersProps["tracing"]> }) {
  const away = (step: number) => (step === 1 ? copy.impactDirect : copy.impactSteps(step));
  const rows = [
    ...trace.steps.slice(1).flatMap((ids, i) =>
      ids.map((id) => {
        const { label, kind } = view.byId.get(id)!;
        return (
          <li key={id}>
            <button type="button" onClick={() => onShow(id)} className={ROW}>
              <RowText kind={kind} name={label} caption={away(i + 1)} />
            </button>
          </li>
        );
      }),
    ),
    ...trace.beside.map(({ id, name, distance }) => (
      <li key={id} className="flex items-start gap-2 py-2">
        <RowText kind="library" name={name} caption={away(distance)} />
      </li>
    )),
  ];
  const change = mode === "change";
  const said = traceWords(mode, trace, impact, answers, copy);
  // The server lists the most affected only.
  const cut = change && typeof impact !== "string" && impact.total_impacted > impact.impacted.length;
  return (
    <Column title={change ? copy.colChange : copy.colReach} empty={said} lede={said} copy={copy} rows={rows}>
      {cut && <p className={NOTE}>{copy.impactListed(impact.impacted.length)}</p>}
    </Column>
  );
}
