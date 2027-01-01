import type { Metadata } from "next";
import Link from "next/link";
import { ShieldCheck } from "lucide-react";
import type {
  ConformanceReport,
  ArchitectureMetrics,
} from "@repowise-dev/api-client/types";
import { getTranslations } from "next-intl/server";
import { PageShell } from "@repowise-dev/ui/shared";
import { PageLede, LedeLink } from "@repowise-dev/ui/shared/page-lede";
import { withInlineCode } from "@repowise-dev/ui/shared/inline-code";
import { EmptyState } from "@repowise-dev/ui/shared/empty-state";
import { OverviewSection } from "@repowise-dev/ui/overview";
import { StatRibbon, type RibbonStat } from "@repowise-dev/ui/stats/stat-ribbon";
import { buildDsm, DsmMatrixView } from "@repowise-dev/ui/workspace/dsm";
import { formatNumber } from "@repowise-dev/ui/lib/format";
import {
  getWorkspaceSystemGraph,
  getWorkspaceConformance,
  getWorkspaceArchitecture,
} from "@/lib/api/workspace";
import { folderBeside, labeller } from "@repowise-dev/ui/workspace/system-map";
import { ConformanceAiPrompt } from "./conformance-ai-prompt";
import { RuleNames, emptyRules } from "./rule-names";

export async function generateMetadata(): Promise<Metadata> {
  const t = await getTranslations("conformance");
  return { title: t("title") };
}

export const revalidate = 30;

/**
 * Whether the conformance analyser has ever produced this report.
 *
 * A report with no `generated_at` was never written a result, and its zero
 * counts are the absence of a check rather than a clean pass. Three states
 * have to stay separate: never ran, ran with no rules to check, and ran
 * against real rules.
 *
 * `generated_at` is now `string | null`, and the checker stamps it whenever it
 * runs. Artifacts written before that carry `""`, which the loader maps to
 * null, so the falsy check covers both.
 */
function reportState(
  report: ConformanceReport | null,
): "unavailable" | "never_ran" | "no_rules" | "checked" {
  if (!report) return "unavailable";
  if (!report.generated_at) return "never_ran";
  if ((report.rules_evaluated ?? 0) === 0) return "no_rules";
  return "checked";
}

/** A service's name, with its folder when the name does not say it. The id is `repo::folder`. */
function nameAndFolder(name: string, id: string): string {
  if (!name) return id;
  const folder = folderBeside({ name, path: id.split("::")[1] ?? null });
  return folder ? `${name} (${folder})` : name;
}

export default async function ConformancePage() {
  const t = await getTranslations("conformance");

  const [sg, cf, arch] = await Promise.allSettled([
    getWorkspaceSystemGraph(),
    getWorkspaceConformance(),
    getWorkspaceArchitecture(),
  ]);

  const graph = sg.status === "fulfilled" ? sg.value : null;
  const report = cf.status === "fulfilled" ? cf.value : null;
  const metrics = arch.status === "fulfilled" ? arch.value : null;

  const state = reportState(report);
  const violations = state === "checked" ? (report?.violations ?? []) : [];
  // Cycle *membership* comes from the report, but the count is recomputed from
  // the graph on every request, so it stays true even when nothing has run.
  const cycles = report?.cycles ?? [];
  const nodes = graph?.nodes ?? [];
  const labelOf = labeller(nodes);
  const serviceName = new Map(nodes.map((n) => [n.id, labelOf(n)]));
  // Null when the graph's evidence is insufficient: a count of zero over a
  // graph with no edges would read as "no cycles", which nothing measured.
  const undetermined = metrics != null && metrics.score === null;
  const cycleCount = metrics?.cycle_count ?? cycles.length;
  // The enumeration budget stopped the count, so it is a floor, not a total.
  const cycleCountCapped = metrics?.cycle_count_capped === true;
  const notDetermined = t("notDetermined");
  const fixed = (value: number | null | undefined, digits: number) =>
    value == null ? "—" : value.toFixed(digits);

  const matrix = buildDsm(graph, report);

  const ribbon: RibbonStat[] = [
    {
      label: t("ribbon.services"),
      value: metrics ? formatNumber(metrics.node_count) : "—",
      sub: t("ribbon.servicesSub"),
    },
    {
      label: t("ribbon.structuralLinks"),
      value: metrics ? formatNumber(metrics.structural_edge_count) : "—",
      sub: t("ribbon.structuralLinksSub"),
    },
    {
      label: t("ribbon.propagationCost"),
      value:
        metrics?.propagation_cost_pct != null
          ? `${metrics.propagation_cost_pct.toFixed(1)}%`
          : "—",
      sub: t("ribbon.propagationCostSub"),
    },
    {
      label: t("ribbon.coreSize"),
      value: metrics?.core_size != null ? formatNumber(metrics.core_size) : "—",
      sub:
        metrics?.core_ratio != null
          ? t("ribbon.coreSizeSubPct", { pct: Math.round(metrics.core_ratio * 100) })
          : t("ribbon.coreSizeSub"),
    },
    {
      label: t("ribbon.cycles"),
      value:
        metrics && !undetermined
          ? cycleCountCapped
            ? t("ribbon.cyclesAtLeast", { count: formatNumber(cycleCount) })
            : formatNumber(cycleCount)
          : "—",
      sub: t("ribbon.cyclesSub"),
    },
  ];

  return (
    <PageShell
      title={t("title")}
      icon={<ShieldCheck />}
      description={t("description")}
    >
      <PageLede
        label={t("ledeLabel")}
        value={fixed(metrics?.score, 1)}
        unit={metrics?.score != null ? t("ledeUnit") : undefined}
        {...(metrics?.architecture_type
          ? {
              band: {
                label: undetermined ? notDetermined : metrics.architecture_type,
              },
            }
          : {})}
        layout="beside"
        action={
          <LedeLink href="/workspace/system-map" LinkComponent={Link}>
            {t("ledeSeeSystemMap")}
          </LedeLink>
        }
      >
        {undetermined ? (
          <p>{t("ledeNotDetermined", { reason: metrics?.evidence?.summary ?? "" })}</p>
        ) : metrics ? (
          <p>
            {t("ledeSentence", {
              pct: fixed(metrics.propagation_cost_pct, 1),
              links: formatNumber(metrics.structural_edge_count),
              services: formatNumber(metrics.node_count),
            })}
          </p>
        ) : (
          <p>{t("ledeNoGraph")}</p>
        )}
        {metrics?.score != null && metrics.evidence?.coverage && (
          <p>
            {t(metrics.evidence.state === "partial" ? "ledeCoveragePartial" : "ledeCoverage", {
              coverage: metrics.evidence.coverage,
            })}
          </p>
        )}
        <RuleSentence state={state} report={report} />
      </PageLede>

      <StatRibbon stats={ribbon} />

      {/*
        The matrix counts a co-change relationship as a filled cell and the
        ribbon's structural-link figure does not, so the two numbers differ by
        design and sit a few hundred pixels apart. Reconciled in
        `dsmDescription` rather than left for the reader to work out, and
        stated there rather than changing the shared matrix's own caption,
        which is accurate for what it counts.
      */}
      <OverviewSection
        title={t("dsmTitle")}
        description={t("dsmDescription")}
      >
        <DsmMatrixView matrix={matrix} {...(metrics ? { metrics } : {})} />
      </OverviewSection>

      {state === "checked" && report && <RuleNames report={report} />}

      <OverviewSection
        title={
          state === "checked"
            ? t("violationsTitleCount", { count: violations.length })
            : t("violationsTitle")
        }
        description={t("violationsDescription")}
        {...(violations.length > 0
          ? { action: <ConformanceAiPrompt violations={violations} /> }
          : {})}
      >
        {violations.length === 0 ? (
          <ViolationsEmptyState state={state} report={report} />
        ) : (
          <ul className="m-0 list-none divide-y divide-[var(--color-border-default)] border-t border-[var(--color-border-default)] p-0">
            {violations.map((v) => (
              <li
                key={`${v.edge_id}:${v.rule_source}:${v.rule_target}`}
                className="py-3.5"
              >
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm">
                  <span className="font-medium text-[var(--color-text-primary)]">
                    {nameAndFolder(v.source_name, v.source)}
                  </span>
                  <span aria-hidden className="text-[var(--color-text-tertiary)]">
                    →
                  </span>
                  <span className="font-medium text-[var(--color-text-primary)]">
                    {nameAndFolder(v.target_name, v.target)}
                  </span>
                  <span className="font-mono text-[11px] text-[var(--color-text-tertiary)]">
                    {v.edge_kind}
                  </span>
                </div>
                <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
                  {t("violationBreaks")}{" "}
                  <span className="font-mono text-[var(--color-warning)]">
                    {v.rule_source} !&gt; {v.rule_target}
                  </span>
                  {v.rule_description ? <>: {withInlineCode(v.rule_description)}</> : null}
                </p>
              </li>
            ))}
          </ul>
        )}
      </OverviewSection>

      <OverviewSection
        title={
          undetermined
            ? t("cyclesTitleUndetermined")
            : cycleCountCapped
              ? t("cyclesTitleAtLeast", { count: cycleCount })
              : t("cyclesTitle", { count: cycleCount })
        }
        description={t("cyclesDescription")}
      >
        {cycles.length === 0 && undetermined ? (
          <EmptyState
            className="p-6"
            title={t("cyclesNotDeterminedTitle")}
            description={metrics?.evidence?.summary ?? ""}
          />
        ) : cycles.length === 0 ? (
          <EmptyState
            className="p-6"
            {...(metrics && cycleCount === 0 ? { tone: "positive" as const } : {})}
            title={
              cycleCount > 0
                ? cycleCountCapped
                  ? t("cyclesDetectedNotListedAtLeast", { count: cycleCount })
                  : t("cyclesDetectedNotListed", { count: cycleCount })
                : t("noCyclesTitle")
            }
            description={
              cycleCount > 0
                ? t("cyclesUnlistedDescription")
                : t("noCyclesDescription")
            }
          />
        ) : (
          <ul className="m-0 list-none divide-y divide-[var(--color-border-default)] border-t border-[var(--color-border-default)] p-0">
            {cycles.map((c) => (
              <li key={c.nodes.join("->")} className="py-3.5">
                <p className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
                  {t("cycleServices", { count: c.length })}
                </p>
                <p className="mt-1 text-sm text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
                  {[...c.nodes, c.nodes[0]!].map((id) => serviceName.get(id) ?? id).join(" → ")}
                </p>
              </li>
            ))}
          </ul>
        )}
      </OverviewSection>
    </PageShell>
  );
}

/** The sentence in the lede that says whether the check has anything to say. */
async function RuleSentence({
  state,
  report,
}: {
  state: ReturnType<typeof reportState>;
  report: ConformanceReport | null;
}) {
  const t = await getTranslations("conformance");
  if (state === "checked") {
    const n = report?.rules_evaluated ?? 0;
    const v = report?.violations?.length ?? 0;
    const empty = emptyRules(report);
    return (
      <p>
        {v === 0
          ? t("ruleCheckedClean", { rules: n })
          : t("ruleCheckedViolations", { rules: n, violations: v })}
        {empty > 0 && <> {t("ruleNames.lede", { count: empty })}</>}
        {report?.matchers_not_checked && <> {t("ruleNames.ledeNotChecked")}</>}
      </p>
    );
  }
  if (state === "no_rules") {
    return (
      <p>
        {t.rich("ruleNoneDeclared", {
          c: (chunks) => (
            <code className="font-mono text-[var(--color-text-primary)]">
              {chunks}
            </code>
          ),
          f: (chunks) => (
            <code className="font-mono text-[var(--color-text-primary)]">
              {chunks}
            </code>
          ),
        })}
      </p>
    );
  }
  return (
    <p>
      {t.rich("ruleNeverRan", {
        c: (chunks) => (
          <code className="font-mono text-[var(--color-text-primary)]">
            {chunks}
          </code>
        ),
      })}
    </p>
  );
}

/**
 * Three empty states, because they mean three different things.
 *
 * Collapsing them into one "no violations" message is the failure this page
 * shipped with: the artifact's zeros are written before anything runs.
 */
async function ViolationsEmptyState({
  state,
  report,
}: {
  state: ReturnType<typeof reportState>;
  report: ConformanceReport | null;
}) {
  const t = await getTranslations("conformance");
  if (state === "checked") {
    // A rule that matched nothing has not passed, so this is no clean result.
    if (emptyRules(report) > 0 || report?.matchers_not_checked) {
      return (
        <EmptyState
          className="p-6"
          title={t("emptyNoRulesBrokenTitle")}
          description={t("emptySomeNamesDescription")}
        />
      );
    }
    return (
      <EmptyState
        tone="positive"
        className="p-6"
        title={t("emptyNoRulesBrokenTitle")}
        description={t("emptyNoRulesBrokenDescription")}
      />
    );
  }
  if (state === "no_rules") {
    return (
      <EmptyState
        className="p-6"
        title={t("emptyNoRulesDeclaredTitle")}
        description={withInlineCode(t("emptyNoRulesDeclaredDescription"))}
      />
    );
  }
  if (state === "never_ran") {
    return (
      <EmptyState
        className="p-6"
        title={t("emptyNotCheckedTitle")}
        description={withInlineCode(t("emptyNotCheckedDescription"))}
      />
    );
  }
  return (
    <EmptyState
      className="p-6"
      title={t("emptyUnavailableTitle")}
      description={t("emptyUnavailableDescription")}
    />
  );
}
