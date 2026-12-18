"use client";

/**
 * Tests host — binds the shared {@link CoverageView} to web's `/api` client
 * and `/repos/:id` routing, and passes its copy in the reader's language. The
 * composition lives in `@repowise-dev/ui/health`; this file only injects the
 * app-specific data fetchers, navigation and strings.
 */

import { useMemo } from "react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import {
  CoverageView,
  type CodeHealthAdapter,
  type CoverageViewCopy,
} from "@repowise-dev/ui/health";
import { COVERAGE_ADD_COMMAND } from "@repowise-dev/ui/overview";
import { fileEntityPath } from "@repowise-dev/ui/shared/entity";
import { formatNumber } from "@repowise-dev/ui/lib/format";
import {
  getHealthCoverage,
  getTestsReaching,
  getHealthOverview,
  getHealthWorkQueue,
  listHealthFindings,
  updateFindingStatus,
} from "@/lib/api/code-health";
import { usePageStepBand } from "@/components/setup/page-step";

export function TestsView({ repoId: id }: { repoId: string }) {
  const router = useRouter();
  const t = useTranslations("views.tests");
  const prefix = `/repos/${id}`;

  const adapter: CodeHealthAdapter = {
    cacheKey: id,
    getOverview: (limit) => getHealthOverview(id, limit),
    listFindings: (opts) => listHealthFindings(id, opts),
    getHealthWorkQueue: (opts) => getHealthWorkQueue(id, opts),
    updateFindingStatus: (findingId, status) =>
      updateFindingStatus(id, findingId, status),
    getCoverage: (opts) => getHealthCoverage(id, opts),
    getTestsReaching: (path) => getTestsReaching(id, path),
    fileHref: (path) => fileEntityPath(prefix, path),
    navigate: (href) => router.push(href),
    renderFileDrawer: () => null,
  };

  const copy = useMemo<CoverageViewCopy>(
    () => ({
      promptLabel: t("promptAction"),
      batchPromptLabel: (count) => t("batchPromptAction", { count }),
      cleanTitle: (files) => t("cleanTitle", { files: formatNumber(files) }),
      cleanDescription: t("cleanBody"),
      unreachedTitle: t("unreachedTitle"),
      unavailableTitle: t("unavailableTitle"),
      unavailableBody: t("unavailableBody"),
      loading: t("loading"),
    }),
    [t],
  );

  // A local index takes its report from the CLI, so the reader is shown it.
  // Tests work from the graph alone; an open coverage step rides above them,
  // and while its band is up the view leaves its own add-a-report ask out
  // (held back until Setup is read, so it never shows and then vanishes).
  const step = usePageStepBand({ repoId: id, view: "repo.tests", className: "mb-4" });
  return (
    <>
      {step.element}
      <CoverageView
        adapter={adapter}
        copy={copy}
        coverageCommand={COVERAGE_ADD_COMMAND}
        setupStepShown={step.shown || !step.settled}
      />
    </>
  );
}
