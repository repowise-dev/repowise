"use client";

import { useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import type { WorkspaceActionsResponse } from "@repowise-dev/types/actions";
import type { WorkspaceRepoEntry } from "@repowise-dev/api-client/types";
import type { WorkspaceBriefingResponse } from "@repowise-dev/api-client/workspace";
import { GOOD_MIN } from "@repowise-dev/types/health";
import { formatDate, getDisplayTimeZone, parseDate } from "@repowise-dev/ui/lib/format";
import { actionsCoverage, leadHorizon, leadSteps, type WorkspaceStep } from "@repowise-dev/ui/workspace/workspace-next-actions";
import { useWorkspaceBriefing } from "@/lib/hooks/use-workspace-briefing";
import { useConnections } from "../repo-connections";
import { changeTotals, pastEnd, proseNote, toWorkItem, type RepoIds } from "../work-items";
import { healthRows, reportLead, type UnreadConnections } from "./report-model";

const NO_LINKS: WorkspaceBriefingResponse["links"] = [];
const UNREAD_REPOS = 4;

export interface ReportData {
  name: string;
  repos: WorkspaceRepoEntry[];
  /** What was found and not followed; null when that was not read. */
  unread: UnreadConnections | null;
  briefing: WorkspaceBriefingResponse | undefined;
  actions: WorkspaceActionsResponse | null;
}

/** What every section of the report reads. */
export function useReport({ repos, briefing: first, actions }: ReportData) {
  const { briefing, stalled } = useWorkspaceBriefing("7d", null, first);
  const [aliases] = useState(() => repos.map((r) => r.alias));
  const connections = useConnections(briefing?.links ?? NO_LINKS, aliases);
  const ids: RepoIds = Object.fromEntries(repos.flatMap((r) => (r.repo_id ? [[r.alias, r.repo_id]] : [])));
  const horizon = actions ? leadHorizon(actions) : "week";
  return {
    briefing,
    stalled,
    aliases,
    connections,
    ids,
    health: healthRows(repos),
    work: (briefing?.changed ?? []).map((x) => toWorkItem(x, ids)),
    changes: briefing ? changeTotals(briefing).changes : 0,
    horizon,
    steps: actions ? leadSteps(actions, horizon) : [],
    coverage: actions ? actionsCoverage(actions) : null,
  };
}

export type Report = ReturnType<typeof useReport>;

/** The seven days in words; null when they are not known. */
export function useRange({ briefing }: Report): string | null {
  const format = useFormatter();
  const w = briefing?.window;
  if (!w?.since || !w.until) return null;
  const range = format.dateTimeRange(parseDate(w.since), parseDate(w.until), {
    day: "numeric",
    month: "long",
    year: "numeric",
    timeZone: getDisplayTimeZone(),
  });
  // Node sets thin spaces around the dash and Chrome plain ones: hydration needs one text.
  return range.replace(/\s/g, " ");
}

/** The report's sentence on health, and the one on what changed. */
export function useLead({ briefing, health, work, changes }: Report, repoCount: number): { lead: string; sub: string } {
  const t = useTranslations("workspaceReport");
  const lead = reportLead(health, repoCount);
  const end = pastEnd(briefing?.window.until);
  const when = end ? t("whenThen", { date: end }) : t("whenNow");
  const sub = () => {
    if (!briefing) return t("subUnknown");
    if (work.length > 0) return t("subShared", { count: work.length, when });
    if (changes > 0) return t("subChanges", { count: changes, when });
    if (briefing.window.until) return t("subNone", { when });
    return briefing.unread?.length ? t("subUnknown") : t("subNoChanges");
  };
  return {
    lead:
      lead.key === "leadUnscored"
        ? t("leadUnscored")
        : "low" in lead
          ? t(lead.key, { low: lead.low, count: lead.count, good: GOOD_MIN })
          : t(lead.key, { count: lead.count }),
    sub: sub(),
  };
}

/** Who a step belongs to: its repository, and the file's main owner when known. */
export function useOwnerOf(actions: WorkspaceActionsResponse | null): (step: WorkspaceStep) => string {
  const t = useTranslations("workspaceReport");
  return (step) => {
    if (step.kind === "cross") return step.action.repos.join(", ");
    const owner = actions?.repos.find((r) => r.alias === step.alias)?.owners?.[step.action.target.path ?? ""];
    return owner ? `${step.alias} · ${t("owner", { name: owner })}` : step.alias;
  };
}

/** The report as plain text, for a chat. */
export function useMessage(report: Report, { name, repos, actions }: ReportData): () => string {
  const t = useTranslations("workspaceReport");
  const ts = useTranslations("views.workspace.since");
  const range = useRange(report);
  const { lead, sub } = useLead(report, repos.length);
  const ownerOf = useOwnerOf(actions);
  const { briefing, work, changes, steps } = report;
  const changed = () =>
    work.length > 0
      ? work.map((x) => `- ${x.title} (${x.repos.map((r) => r.name).join(", ")})`)
      : briefing!.repos.filter((r) => r.changes > 0).map((r) => `- ${r.alias}: ${ts("count", { count: r.changes })}`);
  return () =>
    [
      [name, range].filter(Boolean).join(", "),
      `${lead} ${sub}`,
      ...(changes > 0 ? ["", t("messageChanged"), ...changed()] : []),
      ...(steps.length > 0
        ? ["", t("messageNext"), ...steps.map((s, i) => `${i + 1}. ${s.action.title.replace(/`/g, "")} (${ownerOf(s)})`)]
        : []),
    ].join("\n");
}

/** What the report could not see, a sentence each. */
export function useUnseen(report: Report, { repos, unread }: ReportData): string[] {
  const t = useTranslations("workspaceReport");
  const ts = useTranslations("views.workspace.since");
  const format = useFormatter();
  const summaries = useUnseenChanges(report);
  const files = useUnreadFiles(unread);
  const missed = report.briefing?.unread ?? [];
  const unchecked = (report.coverage?.notChecked ?? []).map((r) => r.alias).filter((a) => !missed.includes(a));
  const cut = (report.briefing?.repos ?? []).filter((r) => r.history_from);
  const behind = repos.filter((r) => r.index_behind === true).map((r) => r.alias);
  return [
    ...(missed.length ? [t("unread", { names: missed.join(", ") })] : []),
    ...(unchecked.length ? [t("unchecked", { names: unchecked.join(", ") })] : []),
    ...files,
    ...cut.map((r) => ts("historyFrom", { name: r.alias, date: formatDate(r.history_from!) })),
    ...summaries,
    ...(behind.length ? [t("behind", { names: format.list(behind), count: behind.length })] : []),
  ];
}

/** Calls and message queues found in the code and not understood. */
function useUnreadFiles(unread: UnreadConnections | null): string[] {
  const t = useTranslations("workspaceReport");
  const lines: string[] = [];
  if (unread?.files.length) {
    const names = unread.files.slice(0, UNREAD_REPOS).map((f) => t("unreadIn", { name: f.alias, count: f.count }));
    const rest = unread.files.slice(UNREAD_REPOS).reduce((n, f) => n + f.count, 0);
    if (rest > 0) names.push(t("unreadElsewhere", { count: rest }));
    lines.push(t("unreadFiles", { list: names.join(", ") }));
  }
  if (unread && unread.addresses > 0) lines.push(t("unreadCalls", { count: unread.addresses }));
  if (unread && unread.topics > 0) lines.push(t("unreadTopics", { count: unread.topics }));
  if (unread && unread.routes > 0) lines.push(t("unreadRoutes", { count: unread.routes }));
  return lines;
}

/** Changes whose shared work is not known, because their summaries are missing or unwritten. */
function useUnseenChanges({ briefing, stalled, work, changes }: Report): string[] {
  const t = useTranslations("workspaceReport");
  const ts = useTranslations("views.workspace.since");
  if (!briefing || changes === 0) return [];
  if (!briefing.changed) {
    const note = proseNote(briefing, stalled);
    return note ? [ts(note)] : [];
  }
  const { missing } = changeTotals(briefing);
  return [
    ...(work.length === 0 ? [t("noShared")] : []),
    ...(missing > 0 ? [t("unsummarized", { count: missing, total: changes })] : []),
  ];
}
