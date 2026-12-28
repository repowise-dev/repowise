"use client";

import { useEffect, useRef, useState, type ComponentType, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { FolderGit2, GitCommitHorizontal, GitMerge, HeartPulse, Waypoints } from "lucide-react";
import { formatScore } from "@repowise-dev/types/health";
import { formatNumber } from "@repowise-dev/ui/lib/format";
import { Button } from "@repowise-dev/ui/ui/button";
import { PICTURE_CAP } from "@repowise-dev/ui/workspace/repo-picture";
import { REPOS } from "../since-panel";
import { averageHealth } from "./report-model";
import { ChangesSection, HealthSection, MapSection, NextSection, UnseenSection } from "./report-sections";
import { useLead, useMessage, useRange, useReport, type Report, type ReportData } from "./use-report";

/** One landscape sheet, white to its edges in either theme. */
const PRINT =
  "@page{size:A4 landscape;margin:11mm}@media print{:root{color-scheme:light!important;--color-bg-root:#fff!important}html,body{background:#fff!important}}";

export function WorkspaceReport(data: ReportData) {
  const report = useReport(data);
  usePrintInLight();
  const healthLeft = healthGoesLeft(report);
  const health = <HealthSection report={report} data={data} />;
  return (
    <div className="print:pr-1 print:[print-color-adjust:exact] print:[zoom:.76]">
      <style>{PRINT}</style>
      <ReportHeader report={report} data={data} />
      <Figures report={report} repoCount={data.repos.length} />
      <div className="grid gap-x-12 gap-y-7 lg:grid-cols-[1.3fr_1fr] print:grid-cols-[1.3fr_1fr]">
        <div className="flex min-w-0 flex-col gap-7">
          <ChangesSection report={report} data={data} />
          <NextSection report={report} data={data} />
          {healthLeft && health}
        </div>
        <div className="flex min-w-0 flex-col gap-7">
          <MapSection report={report} />
          {!healthLeft && health}
          <UnseenSection report={report} data={data} />
        </div>
      </div>
    </div>
  );
}

/** Health goes under the shorter column. In rows: a repository drawn takes about two, what we could not see four. */
function healthGoesLeft({ work, briefing, steps, connections }: Report): boolean {
  const changed = work.length || Math.min((briefing?.repos ?? []).filter((r) => r.changes > 0).length, REPOS) * 2;
  const linked = new Set(connections.links.flatMap((l) => [l.source, l.target])).size;
  // Past what the picture draws there is a short list, about three repositories tall.
  const drawn = linked > PICTURE_CAP ? 3 : linked;
  return changed + steps.length * 2 < drawn * 2 + 4;
}

function ReportHeader({ report, data }: { report: Report; data: ReportData }) {
  const t = useTranslations("workspaceReport");
  const range = useRange(report);
  const { lead, sub } = useLead(report, data.repos.length);
  const message = useMessage(report, data);
  return (
    <header>
      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3">
        <h1 className="text-xs font-normal text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
          {[t("title"), data.name, range].filter(Boolean).join(" · ")}
        </h1>
        <div className="flex flex-wrap gap-2 print:hidden">
          <CopyButton text={message} label={t("copyMessage")} primary />
          <Button size="sm" variant="secondary" onClick={() => window.print()}>
            {t("savePdf")}
          </Button>
          <CopyButton text={() => window.location.href} label={t("copyLink")} />
        </div>
      </div>
      <p className="mb-5 mt-3 max-w-[31em] text-[22px] font-semibold leading-[1.3] text-[var(--color-text-primary)] [text-wrap:balance] sm:text-[26px]">
        {lead} <span className="font-normal text-[var(--color-text-secondary)]">{sub}</span>
      </p>
    </header>
  );
}

function Figures({ report, repoCount }: { report: Report; repoCount: number }) {
  const t = useTranslations("workspaceReport");
  const { briefing, work, changes, connections } = report;
  const average = averageHealth(report.health);
  const pairs = new Set(connections.links.map((l) => [l.source, l.target].sort().join("\n"))).size;
  const counted = briefing && (briefing.window.until || !briefing.unread?.length);
  return (
    <dl className="m-0 mb-6 flex flex-wrap gap-x-6 gap-y-4 border-y border-[var(--color-border-default)] py-3.5">
      <Stat icon={FolderGit2} value={formatNumber(repoCount)} label={t("statRepos", { count: repoCount })} />
      {counted && (
        <Stat icon={GitCommitHorizontal} value={formatNumber(changes)} label={t("statChanges", { count: changes })} />
      )}
      {briefing?.changed && (
        <Stat icon={GitMerge} value={formatNumber(work.length)} label={t("statShared", { count: work.length })} />
      )}
      {average !== null && <Stat icon={HeartPulse} value={formatScore(average)} label={t("statHealth")} />}
      {pairs > 0 && <Stat icon={Waypoints} value={formatNumber(pairs)} label={t("statLinks", { count: pairs })} />}
    </dl>
  );
}

function Stat({
  icon: Icon,
  value,
  label,
}: {
  icon: ComponentType<{ className?: string; strokeWidth?: number }>;
  value: string;
  label: ReactNode;
}) {
  return (
    // The label reads first aloud and sits under its figure on screen.
    <div className="relative flex min-w-32 flex-1 flex-col-reverse justify-end pl-8">
      <dt className="text-xs text-[var(--color-text-secondary)]">
        <Icon
          aria-hidden
          className="absolute left-0 top-1/2 size-[22px] -translate-y-1/2 text-[var(--color-text-secondary)]"
          strokeWidth={1.75}
        />
        {label}
      </dt>
      <dd className="m-0 text-[22px] font-semibold leading-tight tabular-nums text-[var(--color-text-primary)]">{value}</dd>
    </div>
  );
}

function CopyButton({ text, label, primary = false }: { text: () => string; label: string; primary?: boolean }) {
  const t = useTranslations("workspaceReport");
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text());
      setState("copied");
    } catch {
      setState("failed");
    }
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setState("idle"), 1500);
  };
  return (
    <Button size="sm" variant={primary ? "default" : "secondary"} onClick={() => void copy()}>
      <span aria-live="polite">{state === "copied" ? t("copied") : state === "failed" ? t("copyFailed") : label}</span>
    </Button>
  );
}

/** Paper is light: the dark theme is lifted while the page prints. */
function usePrintInLight() {
  useEffect(() => {
    const root = document.documentElement;
    let was = false;
    const before = () => {
      was = root.classList.contains("dark");
      root.classList.remove("dark");
    };
    const after = () => {
      if (was) root.classList.add("dark");
    };
    window.addEventListener("beforeprint", before);
    window.addEventListener("afterprint", after);
    return () => {
      window.removeEventListener("beforeprint", before);
      window.removeEventListener("afterprint", after);
    };
  }, []);
}
