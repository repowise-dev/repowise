"use client";

import { useCallback, useMemo } from "react";
import useSWR from "swr";
import { useRouter, useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";
import {
  ERRORS_COPY,
  PerformanceView,
  writePerformanceFilters,
  type ErrorsCopy,
  type PerformanceFilterState,
  type PerformanceViewAdapter,
} from "@repowise-dev/ui/health";
import { fileEntityPath, symbolEntityPath } from "@repowise-dev/ui/shared/entity";
import {
  getPerformanceOpportunities,
  getPerformanceOpportunity,
  getPerformanceOpportunityFindings,
  listHealthFindings,
} from "@/lib/api/code-health";
import { getRefactoringPlan, getRefactoringPlanPrompt } from "@/lib/api/refactoring";
import { getFileContent } from "@/lib/api/files";
import {
  getErrorGroups,
  getEvidenceTests,
  getMeasured,
  getMeasuredFunctions,
  listEvidenceRuns,
} from "@/lib/api/runtime-evidence";
import { getRelatedWork, relatedWorkHref } from "@/lib/api/related-work";
import { useRuntimeEvidence } from "@/components/setup/use-setup-actions";
import { useSetupData } from "@/components/setup/use-setup";
import { usePageStepBand } from "@/components/setup/page-step";
import { ProductionMoment } from "@/components/production/production-moment";
import {
  PRODUCTION_VIEW,
  pageAsks,
  productionState,
} from "@/components/production/production-state";

/** Shared with the map, which uses the same name to pin a cause's files. */
const OPPORTUNITY_PARAM = "opportunity";

/**
 * The URL as it is now, read at call time. Closing over `useSearchParams`
 * would mint new callbacks on every URL change, and the queue's rows are
 * memoized against them.
 */
function currentParams(): URLSearchParams {
  return new URLSearchParams(window.location.search);
}

/** The Production errors section's words from the catalog; a reason the catalog lacks reads in English. */
function useErrorsCopy(): ErrorsCopy {
  const t = useTranslations("codeHealth.performanceErrors");
  return useMemo(
    () => ({
      title: t("title"),
      lede: t("lede"),
      noErrors: t("noErrors"),
      releaseNote: t("releaseNote"),
      unhandled: t("unhandled"),
      raisedIn: t("raisedIn"),
      noFunction: t("noFunction"),
      releaseNotSet: t("releaseNotSet"),
      sampleAt: (sha) => t("sampleAt", { sha }),
      handler: t("handler"),
      onStack: (count) => t("onStack", { count }),
      events: (count) => t("events", { count }),
      users: (count) => t("users", { count }),
      groups: (groups, placed) => t("groups", { groups, placed }),
      window: (start, end) => t("window", { start, end }),
      tests: (count, capped) => (capped ? t("testsCapped", { count }) : t("tests", { count })),
      testsNone: t("testsNone"),
      testsUnknown: t("testsUnknown"),
      showing: (shown, total) => t("showing", { shown, total }),
      showAll: (count) => t("showAll", { count }),
      moreRuns: (count) => t("moreRuns", { count }),
      reasons: Object.fromEntries(
        Object.keys(ERRORS_COPY.reasons).map((token) => [token, t(`reasons.${token}`)]),
      ),
      connect: (tracker) => t("connect", { tracker }),
      connectButton: t("connectButton"),
    }),
    [t],
  );
}

/**
 * How many runtime runs are stored (profiles, windows, error runs); undefined
 * until read, null when the read failed. Same key as PerformanceView's runs
 * read, so one request serves both.
 */
function useStoredRuns(repoId: string): number | null | undefined {
  const { data, error } = useSWR(`evidence-runs:${repoId}`, () => listEvidenceRuns(repoId), {
    revalidateOnFocus: false,
    shouldRetryOnError: false,
  });
  if (error) return null;
  return data?.runs.length;
}

/**
 * The page's setup step in one of its states: empty (the body is the step,
 * above the static queue), a band under the header (partial or stale), or
 * nothing. Also says which of PerformanceView's own asks the step makes.
 */
function useProductionStep(repoId: string) {
  const { data, error } = useSetupData(repoId);
  const actions = data?.setup?.actions;
  const state = productionState(actions, data !== undefined || error !== undefined, useStoredRuns(repoId));
  const hasPlugin = actions?.some((a) => a.view === PRODUCTION_VIEW && a.rule === "plugin_suggested");
  const band = usePageStepBand({ repoId, view: PRODUCTION_VIEW, nudges: [hasPlugin && "plugins"] });
  const lead =
    state.kind === "empty" ? (
      <ProductionMoment repoId={repoId} offers={state.offers} plugins={data?.setup?.plugins} />
    ) : state.kind === "band" ? (
      band.element
    ) : null;
  return { lead, ...pageAsks(state, band, actions) };
}

export function PerformanceTab({ repoId }: { repoId: string }) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const evidence = useRuntimeEvidence(repoId);
  const step = useProductionStep(repoId);
  // The errors section's tracker line steps aside while the band or the empty body asks for it.
  const runtimeEvidence = evidence && step.hideTracker ? { ...evidence, errorsTracker: null } : evidence;
  const errorsCopy = useErrorsCopy();
  // Held stable across renders: the queue memoizes its rows against it, and a
  // fresh object every render would defeat that for twenty rows at a time.
  const adapter: PerformanceViewAdapter = useMemo(() => {
    const prefix = `/repos/${repoId}`;
    return {
      cacheKey: repoId,
      listFindings: (options) => listHealthFindings(repoId, options),
      getPerformanceOpportunities: (options) => getPerformanceOpportunities(repoId, options),
      getPerformanceOpportunity: (opportunityId, options) =>
        getPerformanceOpportunity(repoId, opportunityId, options),
      getPerformanceOpportunityFindings: (opportunityId, options) =>
        getPerformanceOpportunityFindings(repoId, opportunityId, options),
      getMeasured: (options) => getMeasured(repoId, options),
      listEvidenceRuns: () => listEvidenceRuns(repoId),
      getMeasuredFunctions: (target) => getMeasuredFunctions(repoId, target),
      getEvidenceTests: (options) => getEvidenceTests(repoId, options),
      getErrorGroups: (options) => getErrorGroups(repoId, options),
      getRefactoringPlan: (planId) => getRefactoringPlan(repoId, planId),
      getRefactoringPlanPrompt: async (planId, flavor) =>
        (await getRefactoringPlanPrompt(repoId, planId, { flavor })).text,
      refactoringPlanHref: (planId) =>
        `/repos/${repoId}/refactoring?type=performance_fix&plan=${encodeURIComponent(planId)}`,
      // Onto the one galaxy, on the performance lens, with the cause's files
      // pinned. The map guarantees them a node rather than hoping the size
      // ranking happened to include them.
      mapHref: (opportunityId, filePath) =>
        `/repos/${repoId}/code-health?lens=performance&opportunity=${encodeURIComponent(opportunityId)}&file=${encodeURIComponent(filePath)}`,
      fileHref: (path) => fileEntityPath(prefix, path),
      symbolHref: (symbolId) => symbolEntityPath(prefix, symbolId),
      readSource: (path) => getFileContent(repoId, path),
      getRelatedWork: (filePaths) => getRelatedWork(repoId, filePaths),
      relatedWorkHref: relatedWorkHref(repoId),
      navigate: (href) => router.push(href),
    };
  }, [repoId, router]);

  // Every view is a URL: the tab's state rides flat beside the page's own
  // parameters (`ctx`, `sort`, `page`, `area`, ...), and a link minted with
  // the older `perf` blob is still read and rewritten on the first change.
  const onFiltersChange = useCallback(
    (_search: string, state: PerformanceFilterState) => {
      const sp = currentParams();
      writePerformanceFilters(state, sp);
      const qs = sp.toString();
      router.replace(qs ? `?${qs}` : "?", { scroll: false });
    },
    [router],
  );

  // The open cause rides in the URL beside the filters, so the link the map
  // and the file drawer mint opens it, and so an inspected cause is itself a
  // link worth sending to somebody.
  const onOpenOpportunityChange = useCallback(
    (opportunityId: string | null) => {
      const sp = currentParams();
      if (opportunityId) sp.set(OPPORTUNITY_PARAM, opportunityId);
      else sp.delete(OPPORTUNITY_PARAM);
      const qs = sp.toString();
      router.replace(qs ? `?${qs}` : "?", { scroll: false });
    },
    [router],
  );

  return (
    <div className="space-y-8">
      {step.lead}
      <PerformanceView
        adapter={adapter}
        initialFilters={searchParams.toString()}
        onFiltersChange={onFiltersChange}
        openOpportunityId={searchParams.get(OPPORTUNITY_PARAM)}
        onOpenOpportunityChange={onOpenOpportunityChange}
        runtimeEvidence={runtimeEvidence}
        errorsCopy={errorsCopy}
        stepAsks={step.stepAsks}
      />
    </div>
  );
}
