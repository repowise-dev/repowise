"use client";

/**
 * The answers for one part: who calls it, what it calls, the data and queues
 * it shares, and what a change to it can affect. A row opens to its routes
 * with file and line. Every empty answer says what was not seen, because a
 * missing link is a gap in what was read, not a fact about the system.
 */

import { useEffect, useMemo, useState, type ElementType, type ReactNode } from "react";
import type { ExtractionDiagnostics, RunEvidence, SystemGraph } from "@repowise-dev/types/workspace";
import { ChevronRight } from "lucide-react";
import { AiPromptButton } from "../../health/ai-prompt-button";
import { cn } from "../../lib/cn";
import { FilePath } from "../../shared/file-path";
import { routeKey, type ContractRef, type LoadLinksBetween } from "./link-evidence";
import { dataWords, impactSentence, linkWords, providesWords, topicGaps } from "./link-words";
import type { SystemPageCopy } from "./page-copy";
import { buildPartPrompt } from "./part-prompt";
import { serviceDiagnostics, serviceResolver } from "./system-map-model";
import { RouteRow } from "./system-map-route-row";
import { answersFor, questionsFor, type AnswerRow, type LinkFact, type PartAnswers, type SystemPart, type SystemView } from "./system-view";
import { useEdgeRoutes } from "./use-edge-routes";
import { useImpact, type Impact, type LoadImpact } from "./use-impact";

/** Rows a column lists before "Show more". */
const COLUMN_ROWS = 10;
/** Evidence rows one link lists; the Contracts page has the rest. */
const EVIDENCE_ROWS = 20;
/** Names a sentence lists before "and N more". */
const SENTENCE_NAMES = 5;

/** What the host supplies: its loaders, its routes and the diagnostics it fetched. */
export interface SystemPageHost {
  loadLinksBetween?: LoadLinksBetween | undefined;
  loadImpact?: LoadImpact | undefined;
  diagnostics?: ExtractionDiagnostics | null | undefined;
  contractHref?: ((ref: ContractRef) => string) | undefined;
  repoHref?: ((repo: string) => string | null) | undefined;
  LinkComponent?: ElementType | undefined;
}

export const TEXT_LINK =
  "cursor-pointer text-[var(--color-accent-primary)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";
export const MICRO_LABEL = "font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-secondary)]";
export const NOTE = "text-xs leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]";
const ROW_NAME =
  "group flex w-full cursor-pointer items-start gap-1.5 text-left text-[15px] leading-snug text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";

/** "a, b, c and 4 more". */
export function nameList(ids: readonly string[], view: SystemView, copy: SystemPageCopy, limit = SENTENCE_NAMES): string {
  const names = ids.slice(0, limit).map((id) => view.byId.get(id)?.label ?? id);
  const rest = ids.length - names.length;
  return rest > 0 ? `${names.join(", ")} ${copy.moreNames(rest)}` : names.join(", ");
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
  /** The partner whose evidence the URL opened. */
  openWith: string | null;
  onOpenWith: (partner: string | null) => void;
  onShow: (part: string) => void;
  onClear: () => void;
  copy: SystemPageCopy;
}

export function SystemAnswers(props: SystemAnswersProps) {
  const { part, view, graph, copy, openWith, onOpenWith } = props;
  const answers = useMemo(() => answersFor(view, part.id), [view, part.id]);
  const impact = useImpact(props.loadImpact, part.service);
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set(openWith ? [openWith] : []));
  useEffect(() => {
    if (openWith) setOpen((prior) => (prior.has(openWith) ? prior : new Set([...prior, openWith])));
  }, [openWith]);
  const toggle = (partner: string) => {
    const next = new Set(open);
    if (!next.delete(partner)) next.add(partner);
    setOpen(next);
    onOpenWith(next.has(partner) ? partner : null);
  };
  // Known per service, so only the first program of a service says it.
  const speaks = part.service !== null && view.byService.get(part.service)?.[0]?.id === part.id;
  const unmatched = useMemo(
    () => serviceDiagnostics(props.diagnostics ?? graph.diagnostics, part.service ?? "", serviceResolver(graph)),
    [props.diagnostics, graph, part.service],
  );
  const rows = (list: AnswerRow[], words: (row: AnswerRow) => string) =>
    list.map((row) => (
      <LinkRow key={row.link.id} {...props} row={row} caption={words(row)} open={open.has(row.partner)} onToggle={() => toggle(row.partner)} />
    ));
  const links = (r: AnswerRow) => linkWords(r.link, copy);
  const asks = questionsFor(part.kind);
  const gaps = topicGaps(part, answers.data, copy);
  const reach = (list: AnswerRow[]) => list.findIndex((r) => r.partner === openWith);

  return (
    <div className="flex flex-col gap-4">
      <PartHeader {...props} answers={answers} impact={impact} />
      <div className={cn("grid grid-cols-1 gap-6 sm:grid-cols-2", props.loadImpact && asks.calls ? "lg:grid-cols-[1.3fr_1.3fr_1fr_1fr]" : "lg:grid-cols-3")}>
        {asks.calledBy && <Column title={copy.colCalledBy} empty={copy.calledByNone} copy={copy} reach={reach(answers.calledBy)} rows={rows(answers.calledBy, links)} />}
        {asks.calls && (
          <Column title={copy.colCalls} empty={copy.callsNone} copy={copy} reach={reach(answers.calls)} rows={rows(answers.calls, links)}>
            {speaks && unmatched.unmatched > 0 && <p className={NOTE}>{copy.unmatchedCalls(unmatched.unmatched, reasonList(unmatched.unmatchedByReason, copy))}</p>}
          </Column>
        )}
        {asks.data && (
          <Column title={copy.colData} empty={gaps.length ? "" : copy.dataNone} copy={copy} reach={reach(answers.data)} rows={rows(answers.data, (r) => dataWords(r.link, part.id, copy))}>
            {gaps.map((gap) => (
              <p key={gap} className={NOTE}>
                {gap}
              </p>
            ))}
          </Column>
        )}
        {props.loadImpact && <ImpactColumn impact={impact} answers={answers} view={view} copy={copy} onShow={props.onShow} />}
      </div>
    </div>
  );
}

function PartHeader(props: SystemAnswersProps & { answers: PartAnswers; impact: Impact }) {
  const { part, view, copy, repoHref, LinkComponent, onClear, answers, impact } = props;
  const home = (part.repo && repoHref?.(part.repo)) || null;
  const A = LinkComponent ?? "a";
  // A repository that is one part already gives its name in the heading.
  const where = part.path ? `${part.repo}/${part.path}` : part.repo !== part.name && part.repo;
  const { run } = part;
  const facts = [copy.kind(part.kind), where, run?.what, run?.deployed && copy.deployed, run?.noDeployFile && copy.noDeployFile, providesWords(part, copy)];
  const packages = [
    run && run.libraries.length > 0 && copy.ships(run.libraries.map((l) => l.name).join(", ")),
    answers.importsFrom.length > 0 && copy.importsFrom(nameList(answers.importsFrom, view, copy)),
    answers.importedBy.length > 0 && copy.importedBy(nameList(answers.importedBy, view, copy)),
  ].filter(Boolean);
  return (
    <header className="flex flex-col gap-1">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <h2 tabIndex={-1} className="text-lg font-semibold leading-snug text-[var(--color-text-primary)] outline-none [overflow-wrap:anywhere]">
          {part.name}
        </h2>
        <span className="font-mono text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">{facts.filter(Boolean).join(" · ")}</span>
        <span className="flex items-center gap-4 text-xs font-medium">
          <AiPromptButton label={copy.copyPrompt} copiedLabel={copy.promptCopied} failedLabel={copy.promptFailed} copyText={() => buildPartPrompt({ part, view, answers, impact })} />
          {home && (
            <A href={home} className={TEXT_LINK}>
              {copy.openRepo}
            </A>
          )}
          <button type="button" onClick={onClear} className={TEXT_LINK}>
            {copy.clear}
          </button>
        </span>
      </div>
      {packages.length > 0 && <p className={NOTE}>{packages.join(" ")}</p>}
      {run?.evidence[0] && (
        <p className={NOTE}>
          {copy.readFrom} <EvidencePath row={run.evidence[0]} />: {run.evidence[0].says}
        </p>
      )}
    </header>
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
    <section aria-label={title} className="flex min-w-0 flex-col gap-2">
      <h3 className={MICRO_LABEL}>{title}</h3>
      {said && <p className={NOTE}>{said}</p>}
      {rows.length > 0 && (
        <ul className="m-0 list-none divide-y divide-[var(--color-border-default)] border-y border-[var(--color-border-default)] p-0">
          {all ? rows : rows.slice(0, COLUMN_ROWS)}
        </ul>
      )}
      {hidden > 0 && (
        <button type="button" onClick={() => setAll(!all)} className={cn(TEXT_LINK, "self-start text-xs font-medium")}>
          {all ? copy.showFewer : copy.showMore(hidden)}
        </button>
      )}
      {children}
    </section>
  );
}

function RowText({ name, caption }: { name: string; caption: string }) {
  return (
    <span className="min-w-0">
      <span className="[overflow-wrap:anywhere] group-hover:underline group-hover:underline-offset-2">{name}</span>
      <span className="block text-xs text-[var(--color-text-secondary)]">{caption}</span>
    </span>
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
  const { label } = view.byId.get(row.partner)!;
  return (
    <li className="py-2">
      <button type="button" aria-expanded={open} onClick={onToggle} className={ROW_NAME}>
        <ChevronRight size={14} aria-hidden className={cn("mt-[3px] shrink-0 text-[var(--color-text-secondary)] transition-transform", open && "rotate-90")} />
        <RowText name={label} caption={caption} />
      </button>
      {open && (
        <div className="pl-5 pt-1">
          {row.link.facts.map((fact) => (
            <Evidence key={fact.id} fact={fact} {...props} />
          ))}
          <button type="button" onClick={() => onShow(row.partner)} className={cn(TEXT_LINK, "pt-1 text-left text-xs font-medium")}>
            {copy.showPart(label)}
          </button>
        </div>
      )}
    </li>
  );
}

function EvidencePath({ row }: { row: RunEvidence }) {
  return <FilePath path={row.repo ? `${row.repo}/${row.file}` : row.file} line={row.line} mode="full" />;
}

type EvidenceProps = SystemPageHost & { copy: SystemPageCopy };

function Evidence({ fact, ...props }: EvidenceProps & { fact: LinkFact }) {
  const { evidence } = fact;
  return "rows" in evidence ? <ReadRows {...evidence} copy={props.copy} /> : <EdgeEvidence edge={evidence} {...props} />;
}

/** Evidence that came with the link: what a line says, and where. */
function ReadRows({ rows, total, copy }: { rows: RunEvidence[]; total: number; copy: SystemPageCopy }) {
  if (!rows.length) return <p className={NOTE}>{copy.evidenceNone}</p>;
  return (
    <>
      <ul className="m-0 list-none p-0">
        {rows.map((row, i) => (
          <li key={i} className="flex flex-col gap-0.5 py-2 text-xs text-[var(--color-text-secondary)]">
            <span className="text-[var(--color-text-primary)] [overflow-wrap:anywhere]">{row.says}</span>
            <span className="font-mono">
              <EvidencePath row={row} />
            </span>
          </li>
        ))}
      </ul>
      {total > rows.length && <p className={NOTE}>{copy.evidenceMore(rows.length, total)}</p>}
    </>
  );
}

function EdgeEvidence({ edge, copy, loadLinksBetween, contractHref, LinkComponent }: EvidenceProps & { edge: { source: string; target: string; kind: string } }) {
  const routes = useEdgeRoutes(loadLinksBetween, edge, EVIDENCE_ROWS);
  if (routes?.loading) return <p className={NOTE}>{copy.evidenceLoading}</p>;
  if (routes?.error) return <p className={NOTE}>{copy.evidenceFailed}</p>;
  if (!routes || routes.rows.length === 0) return <p className={NOTE}>{copy.evidenceNone}</p>;
  return (
    <>
      <ul className="m-0 list-none p-0">
        {routes.rows.map((r, i) => (
          <RouteRow key={`${routeKey(r)}#${i}`} row={r} ends={copy.ends(edge.kind)} contractHref={contractHref} LinkComponent={LinkComponent} />
        ))}
      </ul>
      {routes.total > routes.rows.length && <p className={NOTE}>{copy.evidenceMore(routes.rows.length, routes.total)}</p>}
    </>
  );
}

function ImpactColumn({ impact, answers, view, copy, onShow }: { impact: Impact; answers: PartAnswers; view: SystemView; copy: SystemPageCopy; onShow: (id: string) => void }) {
  const said = impactSentence(impact, answers, copy);
  const listed = typeof impact === "string" ? [] : impact.impacted;
  const total = typeof impact === "string" ? 0 : impact.total_impacted;
  const rows = listed.map((n) => {
    // Impact is by service. Several parts can run one, and a library is run by none on its own.
    const at = view.byId.has(n.id) ? [view.byId.get(n.id)!] : (view.byService.get(n.id) ?? []);
    const text = <RowText name={at.map((p) => p.label).join(", ") || n.name} caption={n.distance === 1 ? copy.impactDirect : copy.impactSteps(n.distance)} />;
    return (
      <li key={n.id} className="py-2">
        {at.length ? (
          <button type="button" onClick={() => onShow(at[0]!.id)} className={ROW_NAME}>
            {text}
          </button>
        ) : (
          text
        )}
      </li>
    );
  });
  return (
    <Column title={copy.colChange} empty={said} lede={said} copy={copy} rows={rows}>
      {total > rows.length && rows.length > 0 && <p className={NOTE}>{copy.impactListed(rows.length)}</p>}
    </Column>
  );
}
