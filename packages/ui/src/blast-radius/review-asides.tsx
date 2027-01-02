"use client";

/** The three short lists beside each other: what to read first, who to ask, what usually moves with this. */

import type { ReactNode } from "react";
import { cn } from "../lib/cn";
import { formatNumber } from "../lib/format";
import { splitPath } from "../lib/path-parts";
import { riskySpots, type Reach } from "./blast-map-model";
import { missingPartners, missingPartnersTotal, ownerEmails, ownerName } from "./blast-prompt-input";
import { ACTION, DIM, H3, HealthText, INK, NameBreaks, PathRef, SECTION, useShowAll, type Href } from "./review-parts";
import { count } from "./review-status";
import type { ReachResult } from "./use-reach";

const FIRST = 3;

function Aside({
  title,
  empty,
  rows,
  total,
  note,
}: {
  title: string;
  empty: string;
  rows: { key: string; body: ReactNode }[];
  total: number;
  /** A line under the rows, folded or not. */
  note?: string | null;
}) {
  const { all, showAll, list } = useShowAll<HTMLUListElement>(FIRST);
  const shown = all ? rows : rows.slice(0, FIRST);
  return (
    <div className="min-w-0">
      <h3 className={cn("mb-1", H3)}>{title}</h3>
      {rows.length === 0 && <p className={cn("py-2 text-xs leading-[1.55]", DIM)}>{empty}</p>}
      <ul ref={list} className="divide-y divide-[var(--color-border-default)]">
        {shown.map((r) => (
          <li key={r.key} className="py-2 text-xs leading-[1.55] text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
            {r.body}
          </li>
        ))}
      </ul>
      {rows.length > shown.length && (
        <button type="button" className={cn(ACTION, "mt-1.5")} onClick={showAll}>
          {rows.length < total ? `Show ${formatNumber(rows.length)} of ${formatNumber(total)}` : `Show all ${formatNumber(total)}`}
        </button>
      )}
      {note && <p className={cn("border-t border-[var(--color-border-default)] py-2 text-xs leading-[1.55]", DIM)}>{note}</p>}
    </div>
  );
}

function spotRows(reach: Reach, fileHref: Href) {
  return riskySpots(reach, Infinity).map((m) => {
    const words = [
      m.isHotspot ? "changed often" : "",
      m.untested ? "no test found" : "",
      m.changed ? "changed here" : "imports the change",
    ].filter(Boolean);
    return {
      key: m.path,
      body: (
        <>
          <PathRef path={m.path} href={fileHref?.(m.path)} />
          <br />
          <HealthText m={m} />, {words.join(", ")}
        </>
      ),
    };
  });
}

/** The owners of the changed files, or of what depends on them on a server that does not name those. */
function ownerRows(result: ReachResult, changed: number) {
  const of = result.changed_owners;
  const people = of
    ? of.map((o) => ({ owner: o, name: ownerName(o), why: `owns ${formatNumber(o.files)} of the ${count(changed, "changed file")}` }))
    : result.recommended_reviewers.map((r) => ({ owner: r, name: ownerName(r), why: "owns code that depends on this" }));
  return people.map((p) => ({
    key: p.owner.email,
    body: (
      <>
        <span className={INK} title={ownerEmails(p.owner)}>
          {p.name}
        </span>{" "}
        {p.owner.other_emails?.length ? <span className={DIM}>({ownerEmails(p.owner)}) </span> : null}
        {p.why}
      </>
    ),
  }));
}

/** The server names at most this many owners, so past it what is left may have an owner too. */
const OWNERS_NAMED = 3;

/** Never imply full coverage: how many changed files the people above do not own. */
function ownersNote(result: ReachResult, changed: number): string | null {
  const of = result.changed_owners;
  const rest = of?.length ? changed - of.reduce((n, o) => n + o.files, 0) : 0;
  if (rest <= 0) return null;
  const none = of!.length < OWNERS_NAMED ? "no owner on record" : "another owner, or none on record";
  return `The other ${formatNumber(rest)} ${rest === 1 ? "has" : "have"} ${none}.`;
}

function partnerRows(result: ReachResult, fileHref: Href) {
  return missingPartners(result).map((p) => ({
    key: p.path,
    body: (
      <>
        <PathRef path={p.path} href={fileHref?.(p.path)} />
        <br />
        <span className={DIM}>with</span>{" "}
        <span className="font-mono" title={p.partnerOf}>
          <NameBreaks text={splitPath(p.partnerOf).name} />
        </span>
      </>
    ),
  }));
}

export function ReviewAsides({
  result,
  reach,
  changed,
  fileHref,
}: {
  result: ReachResult;
  reach: Reach;
  /** How many changed files were analyzed: what the owners' figures are of. */
  changed: number;
  fileHref: Href;
}) {
  const spots = spotRows(reach, fileHref);
  const owners = ownerRows(result, changed);
  const partners = partnerRows(result, fileHref);
  return (
    <section aria-label="Before you merge" className={cn(SECTION, "grid gap-x-10 gap-y-7 md:grid-cols-3")}>
      <Aside
        title="Look at first"
        empty="No changed or directly importing file changes often or has poor health."
        rows={spots}
        total={spots.length}
      />
      <Aside
        title="Who to ask"
        empty="No owner known: the changed files are new or have no history."
        rows={owners}
        total={owners.length}
        note={ownersNote(result, changed)}
      />
      <Aside
        title="Usually change with these"
        empty="No file that usually changes with these is missing."
        rows={partners}
        total={Math.max(missingPartnersTotal(result), partners.length)}
      />
    </section>
  );
}
