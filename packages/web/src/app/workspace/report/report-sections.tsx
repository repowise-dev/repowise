"use client";

import Link from "next/link";
import { useTranslations } from "next-intl";
import { EyeOff, HeartPulse, History, ListChecks, Waypoints } from "lucide-react";
import { formatScore } from "@repowise-dev/types/health";
import { actionHref } from "@repowise-dev/ui/overview";
import { HealthBar } from "@repowise-dev/ui/workspace/health-bar";
import { NAME_LINK, PageSection } from "@repowise-dev/ui/workspace/page-section";
import type { SharedWorkItem } from "@repowise-dev/ui/workspace/shared-work";
import { WorkspaceStepRow } from "@repowise-dev/ui/workspace/workspace-next-actions";
import { ConnectionsPicture } from "../repo-connections";
import { ChangesByRepository } from "../since-panel";
import type { RepoIds } from "../work-items";
import { unchanged, type HealthRow } from "./report-model";
import { useLead, useOwnerOf, useUnseen, type Report, type ReportData } from "./use-report";

/** Rows shown before the rest are counted, so the report stays one page. */
const HEALTH_ROWS = 10;

const TEXT = "text-[13.5px] leading-relaxed text-[var(--color-text-secondary)] [overflow-wrap:anywhere]";
const SMALL = "text-xs leading-relaxed text-[var(--color-text-secondary)] [overflow-wrap:anywhere]";

interface SectionProps {
  report: Report;
  data: ReportData;
}

export function ChangesSection({ report, data }: SectionProps) {
  const t = useTranslations("workspaceReport");
  const { sub } = useLead(report, data.repos.length);
  const { briefing, work, changes, ids } = report;
  return (
    <PageSection icon={History} title={t("changed")}>
      {work.length > 0 ? (
        <ul className="m-0 list-none p-0">
          {work.map((x, i) => (
            <WorkRow key={i} item={x} />
          ))}
        </ul>
      ) : changes > 0 ? (
        <ChangesByRepository briefing={briefing!} ids={ids} />
      ) : (
        <p className={`mt-3 ${TEXT}`}>{sub}</p>
      )}
    </PageSection>
  );
}

function WorkRow({ item }: { item: SharedWorkItem }) {
  return (
    <li className="flex flex-wrap items-baseline justify-between gap-x-5 gap-y-0.5 border-b border-[var(--color-border-default)] py-2">
      <h3 className="min-w-0 text-[15px] font-semibold leading-snug text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
        {item.title}
      </h3>
      <span className={SMALL}>
        {item.repos.map((r, k) => (
          <span key={r.name}>
            {k > 0 && ", "}
            {r.changes[0]?.href ? (
              <Link href={r.changes[0].href} title={r.changes[0].title} className={NAME_LINK}>
                {r.name}
              </Link>
            ) : (
              r.name
            )}
          </span>
        ))}
      </span>
    </li>
  );
}

export function NextSection({ report, data }: SectionProps) {
  const t = useTranslations("workspaceReport");
  const tn = useTranslations("views.workspace.next");
  const ownerOf = useOwnerOf(data.actions);
  const { steps, horizon, coverage } = report;
  const none = !coverage ? t("nextFailed") : coverage.checked === 0 ? tn("statusNoneChecked") : t("nextNone");
  return (
    <PageSection icon={ListChecks} title={t("next")}>
      {horizon === "quarter" && steps.some((s) => s.kind === "repo") && <p className={`mt-2 ${SMALL}`}>{tn("fromQuarter")}</p>}
      {steps.length > 0 ? (
        <ul className="m-0 list-none p-0">
          {steps.map((step) => (
            <WorkspaceStepRow
              key={step.key}
              step={step}
              LinkComponent={Link}
              href={
                step.kind === "cross"
                  ? "/workspace/contracts"
                  : actionHref(step.action, `/repos/${step.repoId}`, { performancePath: "production" })
              }
              footer={ownerOf(step)}
            />
          ))}
        </ul>
      ) : (
        <p className={`mt-3 ${TEXT}`}>{none}</p>
      )}
    </PageSection>
  );
}

export function MapSection({ report }: { report: Report }) {
  const t = useTranslations("workspaceReport");
  const { connections, aliases, ids } = report;
  if (connections.links.length === 0) return null;
  return (
    <PageSection icon={Waypoints} title={t("fits")}>
      <div className="mt-3">
        <ConnectionsPicture connections={connections} repos={aliases} ids={ids} />
      </div>
    </PageSection>
  );
}

export function HealthSection({ report, data }: SectionProps) {
  const t = useTranslations("workspaceReport");
  const { health, ids } = report;
  if (data.repos.length === 0) return null;
  const shown = health.slice(0, HEALTH_ROWS);
  const rest = health.slice(HEALTH_ROWS);
  const unscored = data.repos.filter((r) => r.health_score == null).map((r) => r.alias);
  return (
    <PageSection icon={HeartPulse} title={t("health")}>
      <ul className={`m-0 list-none p-0 pt-1.5 ${shown.length > 5 ? "print:grid print:grid-cols-2 print:gap-x-6" : ""}`}>
        {shown.map((row) => (
          <HealthRowItem key={row.alias} row={row} ids={ids} />
        ))}
      </ul>
      {rest.length > 0 && (
        <p className={`mt-1.5 ${SMALL}`}>{t("healthMore", { count: rest.length, score: formatScore(rest[0]!.score) })}</p>
      )}
      {unscored.length > 0 && (
        <p className={`mt-1.5 ${SMALL}`}>{t("healthUnscored", { names: unscored.join(", ") })}</p>
      )}
    </PageSection>
  );
}

function HealthRowItem({ row, ids }: { row: HealthRow; ids: RepoIds }) {
  const t = useTranslations("workspaceReport");
  const id = ids[row.alias];
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-0.5 py-1">
      <span className="w-32 text-sm text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
        {id ? (
          <Link href={`/repos/${id}/code-health`} className={NAME_LINK}>
            {row.alias}
          </Link>
        ) : (
          row.alias
        )}
      </span>
      <HealthBar score={row.score} className="min-w-28 flex-1" />
      {row.before !== null && (
        <span className={SMALL}>{unchanged(row) ? t("sameWeek") : t("wasWeek", { score: formatScore(row.before) })}</span>
      )}
    </li>
  );
}

export function UnseenSection({ report, data }: SectionProps) {
  const t = useTranslations("workspaceReport");
  const unseen = useUnseen(report, data);
  const lines = unseen.length > 0 ? unseen : [report.briefing && data.unread ? t("nothingUnseen") : t("subUnknown")];
  return (
    <PageSection icon={EyeOff} title={t("unseen")}>
      {lines.map((line) => (
        <p key={line} className={`mt-2 ${TEXT}`}>
          {line}
        </p>
      ))}
      <p className={`mt-2 print:hidden ${SMALL}`}>
        {t.rich("evidence", { code: (text) => <code className="font-mono">{text}</code> })}
      </p>
    </PageSection>
  );
}
