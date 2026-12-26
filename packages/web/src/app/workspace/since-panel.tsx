"use client";

import Link from "next/link";
import useSWR from "swr";
import { useTranslations } from "next-intl";
import { History } from "lucide-react";
import type { WorkspaceBriefingResponse } from "@repowise-dev/api-client/workspace";
import { formatDate } from "@repowise-dev/ui/lib/format";
import { Segmented } from "@repowise-dev/ui/shared/segmented";
import { INK_LINK, NAME_LINK, PageSection } from "@repowise-dev/ui/workspace/page-section";
import { SharedWorkList } from "@repowise-dev/ui/workspace/shared-work";
import { listChanges, type BriefingWindowKind } from "@/lib/api/changes";
import { byChangeHref, changeHref } from "@/lib/changes";
import { markerDate } from "@/lib/since-marker";
import { changeTotals, proseNote, repoHref, toWorkItem, type RepoIds } from "./work-items";

const NOTE = "mt-2.5 text-xs leading-relaxed text-[var(--color-text-secondary)] [overflow-wrap:anywhere]";
/** Repositories listed when there is no written work to show. */
export const REPOS = 5;

/** What changed across the workspace in one window: the work that spanned repositories, else each one's newest change. */
export function SincePanel({
  briefing,
  loading,
  failed,
  stalled,
  kind,
  marker,
  ids,
  onKind,
  onRetry,
}: {
  /** This window's briefing, or the last one shown while the next loads. */
  briefing: WorkspaceBriefingResponse | undefined;
  loading: boolean;
  failed: boolean;
  stalled: boolean;
  kind: BriefingWindowKind;
  marker: string | null;
  ids: RepoIds;
  onKind: (kind: BriefingWindowKind) => void;
  onRetry: () => void;
}) {
  const t = useTranslations("views.workspace.since");
  const tw = useTranslations("views.workspace");
  return (
    <PageSection
      icon={History}
      title={t("title")}
      action={
        <Segmented<BriefingWindowKind>
          variant="plain"
          label={t("windowLabel")}
          value={kind}
          onChange={onKind}
          options={[
            { value: "since", label: t("last"), disabledReason: marker ? undefined : t("lastFirst") },
            { value: "7d", label: t("week") },
            { value: "30d", label: t("month") },
          ]}
        />
      }
    >
      <p role="status" className={failed || (loading && !briefing) ? "mt-3 text-[13.5px] text-[var(--color-text-secondary)]" : "sr-only"}>
        {failed ? t("failed") : loading ? t("loading") : ""}
      </p>
      {failed && (
        <button type="button" onClick={onRetry} className={`${INK_LINK} mt-2 text-[13px]`}>
          {tw("retry")}
        </button>
      )}
      {briefing && !failed && (
        <div aria-busy={loading || undefined} inert={loading || undefined} className={loading ? "opacity-50" : undefined}>
          <Body briefing={briefing} stalled={stalled && !loading} marker={marker} ids={ids} />
        </div>
      )}
    </PageSection>
  );
}

function Body({
  briefing: b,
  stalled,
  marker,
  ids,
}: {
  briefing: WorkspaceBriefingResponse;
  stalled: boolean;
  marker: string | null;
  ids: RepoIds;
}) {
  const t = useTranslations("views.workspace.since");
  const { window: w } = b;
  const { changes: total } = changeTotals(b);
  const range =
    w.kind === "since"
      ? t("rangeSince", { date: formatDate(markerDate(marker) ?? w.since ?? "") })
      : t("rangeDays", { days: w.kind === "30d" ? 30 : 7, date: formatDate(w.until ?? "") });
  const work = b.changed ?? [];
  const notes = useNotes(b, stalled, range);

  return (
    <>
      {work.length > 0 ? (
        <SharedWorkList
          key={`${w.kind} ${w.until}`}
          items={work.map((x) => toWorkItem(x, ids))}
          moreLabel={(count) => t("showMore", { count })}
          LinkComponent={Link}
        />
      ) : total > 0 ? (
        <ChangesByRepository briefing={b} ids={ids} />
      ) : (
        <p className="mt-3 text-[13.5px] text-[var(--color-text-secondary)]">
          {!w.until && b.unread?.length ? t("unknown") : w.until || w.since ? t("none", { range }) : t("noneYet")}
        </p>
      )}
      {notes.length > 0 && <p className={NOTE}>{notes.join(" ")}</p>}
    </>
  );
}

/** What to know about the list above: its range, and what may be missing from it. */
function useNotes(b: WorkspaceBriefingResponse, stalled: boolean, range: string): string[] {
  const t = useTranslations("views.workspace.since");
  const { changes, missing } = changeTotals(b);
  const notes: string[] = [];
  if (changes > 0 && b.changed) {
    notes.push(b.changed.length > 0 ? t("from", { count: changes, range }) : t("noShared", { range }));
    if (missing > 0) notes.push(t("unsummarized", { count: missing }));
  } else if (changes > 0) {
    const note = proseNote(b, stalled);
    if (note) notes.push(t(note));
  }
  if (b.window.history_reset) notes.push(t("historyReset"));
  for (const r of b.repos) {
    if (r.history_from) notes.push(t("historyFrom", { name: r.alias, date: formatDate(r.history_from) }));
  }
  if (b.unread?.length) notes.push(t("unread", { names: b.unread.join(", ") }));
  return notes;
}

/** Each repository's changes in the window, the most first. */
export function ChangesByRepository({ briefing, ids }: { briefing: WorkspaceBriefingResponse; ids: RepoIds }) {
  const t = useTranslations("views.workspace.since");
  const changed = briefing.repos.filter((r) => r.changes > 0).sort((a, b) => b.changes - a.changes);
  const link = (href: string | null, text: string) =>
    href ? (
      <Link href={href} className={NAME_LINK}>
        {text}
      </Link>
    ) : (
      text
    );
  return (
    <>
      <ul className="m-0 list-none p-0">
        {changed.slice(0, REPOS).map((r) => (
          <li key={r.alias} className="border-b border-[var(--color-border-default)] py-3">
            <div className="flex flex-wrap items-baseline justify-between gap-x-4">
              <h3 className="text-[15px] font-semibold leading-snug text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
                {link(repoHref(ids, r.alias), r.alias)}
              </h3>
              <span className="text-[13px] text-[var(--color-text-secondary)]">
                {link(ids[r.alias] ? byChangeHref(ids[r.alias]!) : null, t("count", { count: r.changes }))}
              </span>
            </div>
            {ids[r.alias] && <NewestChange repoId={ids[r.alias]!} />}
          </li>
        ))}
      </ul>
      {changed.length > REPOS && <p className={NOTE}>{t("moreRepos", { count: changed.length - REPOS })}</p>}
    </>
  );
}

/** A repository's newest change by name; nothing until it is read, or if it cannot be. */
function NewestChange({ repoId }: { repoId: string }) {
  const t = useTranslations("views.workspace.since");
  const { data } = useSWR(`newest-change:${repoId}`, () => listChanges(repoId, { limit: 1 }));
  const change = data?.items[0];
  return (
    <p className="mt-0.5 min-h-[1.6em] text-[13.5px] leading-relaxed text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
      {change && (
        <>
          {t("newest")}{" "}
          <Link href={changeHref(repoId, change.id)} className={NAME_LINK}>
            {change.headline ?? change.title}
          </Link>
        </>
      )}
    </p>
  );
}
