"use client";

/**
 * The evidence behind one link, one row per route: what is called, then the
 * line that calls it and the line that serves it. Rows come from the host's
 * loader for a stored edge, or with the link itself from the run view.
 */

import type { ElementType } from "react";
import { ArrowRight } from "lucide-react";
import type { RunEvidence, ServiceLinkEntry } from "@repowise-dev/types/workspace";
import { disambiguateBasenames } from "../../lib/format";
import { linkStrategyCopy, strategyNeedsCheck } from "../link-provenance";
import { routeKey, routeTitle, type ContractRef, type LoadLinksBetween } from "./link-evidence";
import { NOTE } from "./map-styles";
import type { SystemPageCopy } from "./page-copy";
import type { LinkFact } from "./system-view";
import { useEdgeRoutes } from "./use-edge-routes";

/** Rows one link lists; the Contracts page has the rest. */
const EVIDENCE_ROWS = 20;

export interface EvidenceHost {
  loadLinksBetween?: LoadLinksBetween | undefined;
  contractHref?: ((ref: ContractRef) => string) | undefined;
  /** The page of one file, or null when the host has none for its repository. */
  fileHref?: ((repo: string, path: string) => string | null) | undefined;
  LinkComponent?: ElementType | undefined;
}

interface FileEnd {
  /** What happens there, such as "called from"; said to a screen reader and on hover. */
  says: string;
  repo: string | null;
  file: string;
  line?: number | null | undefined;
}

interface EvidenceRow {
  key: string;
  title: string;
  href?: string | undefined;
  /** Each way it runs, from where to where, or a place it was read. */
  ways: FileEnd[][];
  /** Said when the match itself needs a look. */
  note?: { label: string; meaning: string } | undefined;
}

/** The matching rule, named only when the reader should check it, or when it is not a call: a gateway's route, a table name. */
function strategyNote(strategy: string | null | undefined): EvidenceRow["note"] {
  if (!strategyNeedsCheck(strategy) && strategy !== "gateway_route" && strategy !== "shared_table") return undefined;
  const copy = linkStrategyCopy(strategy);
  return copy ? { label: copy.label, meaning: copy.meaning } : undefined;
}

function fromEntry(row: ServiceLinkEntry, copy: SystemPageCopy, contractHref: EvidenceHost["contractHref"]): EvidenceRow {
  const base = { key: routeKey(row), title: routeTitle(row) };
  const { link: l, package_dep: d, co_change: c } = row;
  if (l) {
    const [consumes, provides] = copy.ends(row.kind);
    const consumer: FileEnd = { says: consumes, repo: l.consumer_repo, file: l.consumer_file, line: row.consumer_line };
    const provider: FileEnd = { says: provides, repo: l.provider_repo, file: l.provider_file, line: row.provider_line };
    return {
      ...base,
      href: contractHref?.({ contract_id: l.contract_id, repo: l.provider_repo, file_path: l.provider_file }),
      // A message goes from its sender to its reader.
      ways: [row.kind === "event" ? [provider, consumer] : [consumer, provider]],
      note: strategyNote(l.strategy),
    };
  }
  if (d) return { ...base, ways: [[{ says: copy.declaredIn, repo: d.source_repo, file: d.source_manifest }]] };
  if (c) {
    return {
      ...base,
      title: copy.changedTogether(c.frequency),
      ways: [
        [
          { says: "", repo: c.source_repo, file: c.source_file },
          { says: "", repo: c.target_repo, file: c.target_file },
        ],
      ],
    };
  }
  return { ...base, ways: [] };
}

/** How the run view words the two sides of a contract. */
const SIDE = /^(calls|sends|serves|receives) (.+)$/;

/** Entries that say the same thing become one row: each calling line, with the line that serves it when there is one. */
function fromRead(rows: readonly RunEvidence[], copy: SystemPageCopy): EvidenceRow[] {
  const out = new Map<string, { starts: FileEnd[]; ends: FileEnd[] }>();
  for (const row of rows) {
    const [, side, what] = SIDE.exec(row.says) ?? [];
    const title = what ?? row.says;
    const [consumes, provides] = copy.ends(side === "sends" || side === "receives" ? "event" : "http");
    const says = side === "calls" || side === "receives" ? consumes : side ? provides : copy.readFrom;
    const at = out.get(title) ?? { starts: [], ends: [] };
    const end: FileEnd = { says, repo: row.repo, file: row.file, line: row.line };
    if (side === "calls" || side === "sends") at.starts.push(end);
    else at.ends.push(end);
    out.set(title, at);
  }
  return [...out].map(([title, { starts, ends }]) => ({
    key: title,
    title,
    ways: [...starts.map((s, i) => (ends[i] ? [s, ends[i]] : [s])), ...ends.slice(starts.length).map((e) => [e])],
  }));
}

const fullPath = ({ repo, file }: FileEnd) => (repo ? `${repo}/${file}` : file);

/** Short names that tell the files apart; an index file says nothing without its folder. */
function shortNames(rows: readonly EvidenceRow[]): Map<string, string> {
  const names = disambiguateBasenames(rows.flatMap((r) => r.ways.flat().map(fullPath)));
  for (const [path, name] of names) if (/^(index|main|mod|__init__)\.\w+$/.test(name)) names.set(path, path.split("/").slice(-2).join("/"));
  return names;
}

export function FileLink({ end, name, fileHref, LinkComponent }: { end: FileEnd; name?: string | undefined } & Pick<EvidenceHost, "fileHref" | "LinkComponent">) {
  const full = `${fullPath(end)}${end.line ? `:${end.line}` : ""}`;
  const text = (
    <>
      {name ?? fullPath(end)}
      {end.line ? <span className="tabular-nums">:{end.line}</span> : null}
    </>
  );
  const href = end.repo ? fileHref?.(end.repo, end.file) : null;
  const A = LinkComponent ?? "a";
  const says = [end.says, full].filter(Boolean).join(" ");
  if (!href) {
    return (
      <span title={says} className="font-mono text-xs [overflow-wrap:anywhere]">
        <span className="sr-only">{says}</span>
        <span aria-hidden>{text}</span>
      </span>
    );
  }
  return (
    <A href={href} title={says} aria-label={says} className="rounded-sm font-mono text-xs underline-offset-[3px] [overflow-wrap:anywhere] hover:text-[var(--color-text-primary)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]">
      {text}
    </A>
  );
}

const ROUTE = /^([A-Z]+) (\/.*)$/;

function RouteTitle({ row, LinkComponent }: { row: EvidenceRow; LinkComponent: EvidenceHost["LinkComponent"] }) {
  const [, method, path] = ROUTE.exec(row.title) ?? [];
  // Every parameter is stored under one name, which says nothing.
  const words = (path ?? row.title).replaceAll("{param}", "{…}");
  const A = LinkComponent ?? "a";
  return (
    <p className="m-0 flex gap-2 font-mono text-xs font-semibold text-[var(--color-text-primary)]">
      {method && <span className="min-w-11 shrink-0 text-[var(--color-accent-secondary)]">{method}</span>}
      {row.href ? (
        <A href={row.href} className="min-w-0 rounded-sm underline-offset-[3px] [overflow-wrap:anywhere] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]">
          {words}
        </A>
      ) : (
        <span className="min-w-0 [overflow-wrap:anywhere]">{words}</span>
      )}
    </p>
  );
}

function Rows({ rows, fileHref, LinkComponent }: { rows: readonly EvidenceRow[] } & Pick<EvidenceHost, "fileHref" | "LinkComponent">) {
  const names = shortNames(rows);
  return (
    <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
      {rows.map((row, i) => (
        <li key={`${row.key}#${i}`} className="rounded-lg bg-[var(--color-bg-wash)] px-2.5 py-2">
          <RouteTitle row={row} LinkComponent={LinkComponent} />
          {row.ways.map((ends, way) => (
            <p key={way} className="m-0 mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[var(--color-text-secondary)]">
              {ends.map((end, at) => (
                <span key={at} className="contents">
                  {at > 0 && <ArrowRight size={12} aria-hidden className="shrink-0" />}
                  <FileLink end={end} name={names.get(fullPath(end))} fileHref={fileHref} LinkComponent={LinkComponent} />
                </span>
              ))}
            </p>
          ))}
          {row.note && (
            <p className={NOTE} title={row.note.meaning}>
              {row.note.label}
            </p>
          )}
        </li>
      ))}
    </ul>
  );
}

type EvidenceProps = EvidenceHost & { fact: LinkFact; copy: SystemPageCopy };

export function Evidence({ fact, ...props }: EvidenceProps) {
  const { evidence } = fact;
  if (!("rows" in evidence)) return <EdgeEvidence edge={evidence} {...props} />;
  const { copy } = props;
  if (!evidence.rows.length) return <p className={NOTE}>{copy.evidenceNone}</p>;
  const rows = fromRead(evidence.rows, copy);
  // The server counts lines, two to a route, so the routes left out are counted by the fact.
  const [shown, total] = fact.count > rows.length ? [rows.length, fact.count] : [evidence.rows.length, evidence.total];
  return (
    <>
      <Rows rows={rows} {...props} />
      {evidence.total > evidence.rows.length && <p className={NOTE}>{copy.evidenceMore(shown, total)}</p>}
    </>
  );
}

function EdgeEvidence({ edge, copy, loadLinksBetween, contractHref, ...host }: EvidenceHost & { edge: { source: string; target: string; kind: string }; copy: SystemPageCopy }) {
  const routes = useEdgeRoutes(loadLinksBetween, edge, EVIDENCE_ROWS);
  if (routes?.loading) return <p className={NOTE}>{copy.evidenceLoading}</p>;
  if (routes?.error) return <p className={NOTE}>{copy.evidenceFailed}</p>;
  if (!routes || routes.rows.length === 0) return <p className={NOTE}>{copy.evidenceNone}</p>;
  return (
    <>
      <Rows rows={routes.rows.map((r) => fromEntry(r, copy, contractHref))} {...host} />
      {routes.total > routes.rows.length && <p className={NOTE}>{copy.evidenceMore(routes.rows.length, routes.total)}</p>}
    </>
  );
}

