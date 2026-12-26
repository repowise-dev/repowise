"use client";

import Link from "next/link";
import { useMemo, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import type { WorkspaceBriefingResponse } from "@repowise-dev/api-client/workspace";
import { OverviewSection, RepoIdentityHeader, type RepoRow } from "@repowise-dev/ui/overview";
import { ACTION_LINK } from "@repowise-dev/ui/shared/link-styles";
import { WorkspaceRepoRows } from "@repowise-dev/ui/workspace/workspace-repo-rows";
import { repoRowsCopy } from "@/components/repos/repo-rows-copy";
import { byChangeHref } from "@/lib/changes";
import { useKeepSeen, useSinceWindow } from "@/lib/hooks/use-since-window";
import { useWorkspaceBriefing } from "@/lib/hooks/use-workspace-briefing";
import { ConnectionsPicture, dependents, mapHref, useConnections } from "./repo-connections";
import { SincePanel } from "./since-panel";
import { OVERVIEW_ROWS, firstSentence, pastEnd, repoHref, splitNames, type RepoIds } from "./work-items";

/** Repositories the opening names when there is no written text; the picture has the rest. */
const SENTENCES = 4;
const LINK = `rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] ${ACTION_LINK}`;
const NO_LINKS: WorkspaceBriefingResponse["links"] = [];

interface OverviewRow {
  repo: RepoRow;
  repoId: string | null;
  /** Stands in for a purpose nobody wrote. */
  size?: string | undefined;
}

/**
 * The workspace Overview's body. One window, chosen in "What changed",
 * drives the changes there and in the rows; the text and the picture do not
 * depend on it, so they stay while a window loads.
 */
export function WorkspaceOverviewView({
  name,
  seenId,
  status,
  notice,
  rows,
  first,
  actions,
  actNow = false,
  next,
  sync,
  footer,
}: {
  name: string;
  /** What this browser keeps "last visit" under. */
  seenId: string;
  status: string;
  notice?: ReactNode;
  rows: OverviewRow[];
  /** The repositories a large workspace opens on, by alias; the first rows when not given. */
  first?: readonly string[] | undefined;
  /** What a row needs done, by alias. */
  actions: Record<string, ReactNode>;
  /** "Do next" holds something that cannot wait: it then comes before what changed, as on a repository's page. */
  actNow?: boolean;
  next: ReactNode;
  sync: ReactNode;
  footer: ReactNode;
}) {
  const t = useTranslations("views.workspace");
  const tr = useTranslations("repoRows");
  const { marker, kind, setKind } = useSinceWindow(seenId);
  const { briefing, error, stalled, reload } = useWorkspaceBriefing(kind, marker);
  useKeepSeen(seenId, marker, briefing?.window);
  const [last, setLast] = useState<WorkspaceBriefingResponse | undefined>(undefined);
  if (briefing && briefing !== last) setLast(briefing);
  const shown = briefing ?? last;

  const ids: RepoIds = Object.fromEntries(rows.flatMap((r) => (r.repoId ? [[r.repo.id, r.repoId]] : [])));
  const key = rows.map((r) => r.repo.id).join("\n");
  const aliases = useMemo(() => key.split("\n"), [key]);
  const connections = useConnections(shown?.links ?? NO_LINKS, aliases);
  const facts = new Map((shown?.repos ?? []).map((r) => [r.alias, r]));
  // Only the first sentence is on screen until the text is opened.
  const described = new Set(splitNames(firstSentence(shown?.overview ?? ""), aliases).map((p) => p.repo));

  const list = useRepoList(rows, first);

  // The slots come from the server page. React cannot mark a streamed element as a
  // fixed child and asks it for a key, so each one stands alone in a fragment.
  return (
    <>
      <RepoIdentityHeader
        name={name}
        avatar={false}
        actions={<>{sync}</>}
        notice={
          <div className="grid items-start gap-x-14 gap-y-7 lg:grid-cols-[1.35fr_1fr]">
            <div className="flex min-w-0 flex-col gap-3">
              <p className="m-0 text-xs text-[var(--color-text-tertiary)]">{status}</p>
              <About briefing={shown} connections={connections} aliases={aliases} ids={ids} />
              <>{notice}</>
            </div>
            {/* Holds the picture's room until the first answer, so the page does not jump. */}
            <div className={shown || error ? "min-w-0" : "min-h-56 min-w-0"}>
              <ConnectionsPicture connections={connections} repos={aliases} ids={ids} linkClass={`${LINK} text-xs`} />
            </div>
          </div>
        }
      />

      <OverviewSection title={t("reposTitle")} action={list.search}>
        <WorkspaceRepoRows
          LinkComponent={Link}
          copy={{
            repository: t("rowsRepository"),
            health: t("rowsHealth"),
            changes: windowTitle(t, shown?.window),
            changeCount: (count) => t("since.count", { count }),
            connected: t("rowsConnected"),
            rows: { ...repoRowsCopy(tr), lineMissing: t("lineMissingWorkspace") },
          }}
          rows={list.rows.map(({ repo, repoId, size }) => {
            const fact = facts.get(repo.id);
            const line = connections.line(repo.id);
            return {
              repo,
              // The text above already says what it names; a size stands in for a text nobody wrote.
              purpose: size ?? (described.has(repo.id) ? "" : firstSentence(fact?.purpose ?? "")),
              healthHref: repoId ? `/repos/${repoId}/code-health` : null,
              changes: fact ? fact.changes : null,
              changesHref: repoId ? byChangeHref(repoId) : null,
              connected: line ?? (fact ? t("connect.none") : null),
              connectedHref: line ? mapHref(repo.id) : null,
              action: actions[repo.id],
            };
          })}
        />
        {list.foot}
      </OverviewSection>

      {actNow && <>{next}</>}
      <SincePanel
        briefing={shown}
        loading={!briefing && !error}
        failed={!!error && !briefing}
        stalled={stalled}
        kind={kind}
        marker={marker ?? null}
        ids={ids}
        onKind={setKind}
        onRetry={reload}
      />
      {!actNow && <>{next}</>}
      <>{footer}</>
    </>
  );
}

/** The changes column's title, with the window its numbers are for. */
function windowTitle(
  t: ReturnType<typeof useTranslations<"views.workspace">>,
  window: WorkspaceBriefingResponse["window"] | undefined,
): string {
  if (!window) return t("rowsChanges");
  if (window.kind === "since") return t("since.rowSince");
  const days = window.kind === "30d" ? 30 : 7;
  const old = pastEnd(window.until);
  return old ? t("since.rowDaysTo", { days, date: old }) : t("since.rowDays", { days });
}

/**
 * The repositories listed: all of them, or in a large workspace the first few
 * with a search over the rest. A search shows its matches in the rows' order.
 */
function useRepoList(rows: readonly OverviewRow[], first: readonly string[] | undefined) {
  const t = useTranslations("views.workspace");
  const [query, setQuery] = useState("");
  const [all, setAll] = useState(false);
  if (rows.length <= OVERVIEW_ROWS) return { rows, search: null, foot: null };
  const terms = query.toLowerCase().split(/\s+/).filter(Boolean);
  const found = rows.filter((r) => terms.every((term) => r.repo.name.toLowerCase().includes(term)));
  const lead = new Set(first ?? rows.slice(0, OVERVIEW_ROWS).map((r) => r.repo.id));
  const short = terms.length > 0 ? found.slice(0, OVERVIEW_ROWS) : rows.filter((r) => lead.has(r.repo.id));
  return {
    rows: all ? found : short,
    search: (
      <input
        type="search"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder={t("rowsFind")}
        aria-label={t("rowsFind")}
        className="w-52 max-w-full rounded-md border border-[var(--color-border-default)] bg-transparent px-2.5 py-1.5 text-xs text-[var(--color-text-primary)] placeholder:text-[var(--color-text-tertiary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] max-sm:min-h-10 max-sm:w-full"
      />
    ),
    foot: (
      <>
        <p role="status" className={found.length > 0 ? "sr-only" : "m-0 text-sm text-[var(--color-text-secondary)]"}>
          {terms.length === 0 ? "" : found.length > 0 ? t("rowsFound", { count: found.length }) : t("rowsNoMatch", { query: query.trim() })}
        </p>
        {found.length > OVERVIEW_ROWS && (
          <button type="button" onClick={() => setAll((v) => !v)} className={`self-start text-xs ${LINK}`}>
            {all ? t("rowsShowFewer") : t("rowsShowAll", { count: found.length })}
          </button>
        )}
      </>
    ),
  };
}

/** What the repositories are together: the written text, else what depends on what. One sentence, the rest on request. */
function About({
  briefing,
  connections,
  aliases,
  ids,
}: {
  briefing: WorkspaceBriefingResponse | undefined;
  connections: ReturnType<typeof useConnections>;
  aliases: readonly string[];
  ids: RepoIds;
}) {
  const t = useTranslations("views.workspace");
  const [open, setOpen] = useState(false);
  const link = (alias: string) => {
    const href = repoHref(ids, alias);
    return href ? (
      <Link href={href} className={LINK}>
        {alias}
      </Link>
    ) : (
      alias
    );
  };
  if (!briefing) return null;
  const { overview } = briefing;
  const lead = firstSentence(overview ?? "");
  const all = dependents(connections, aliases).slice(0, SENTENCES);
  const sentences = open ? all : all.slice(0, 1);
  const more = overview ? lead.length < overview.trim().length : all.length > 1;
  return (
    <p className="m-0 max-w-[64ch] text-sm leading-relaxed text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
      {overview
        ? splitNames(open ? overview : lead, aliases).map((p, i) => <span key={i}>{p.repo ? link(p.repo) : p.text}</span>)
        : sentences.length > 0
          ? sentences.map((alias) => (
              <span key={alias}>
                {t.rich("connect.sentence", { repo: () => link(alias), does: connections.does(alias)! })}{" "}
              </span>
            ))
          : t("noConnections")}
      {more && (
        <>
          {" "}
          <button type="button" aria-expanded={open} onClick={() => setOpen((v) => !v)} className={`text-xs ${LINK}`}>
            {t(open ? "less" : "more")}
          </button>
        </>
      )}
    </p>
  );
}
