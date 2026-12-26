import type { Metadata } from "next";
import { DocsHeader } from "@/components/docs/docs-header";
import { FreshnessTableWithRegenerate } from "@/components/coverage/freshness-table-wrapper";
import type { FreshnessRow } from "@repowise-dev/ui/coverage/freshness-table";
import { PageLede } from "@repowise-dev/ui/shared/page-lede";
import { ProportionBar } from "@repowise-dev/ui/shared/proportion-bar";
import { listAllPages } from "@/lib/api/pages";
import { formatNumber } from "@repowise-dev/ui/lib/format";
import { getTranslations } from "next-intl/server";
import { HostedNudgeSlot } from "@/components/hosted/hosted-nudge-slot";
import { ApiError } from "@repowise-dev/ui/shared/api-error";
import { PageFrame } from "@repowise-dev/ui/shared/page-shell";

export const metadata: Metadata = { title: "Doc freshness" };

/** A page row cut to the columns this page shows, so the client props carry only those. */
function toFreshnessRow(p: FreshnessRow): FreshnessRow {
  return {
    id: p.id,
    target_path: p.target_path,
    page_type: p.page_type,
    freshness_status: p.freshness_status,
    confidence: p.confidence,
    model_name: p.model_name,
    updated_at: p.updated_at,
  };
}

export default async function CoveragePage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  const t = await getTranslations("views.docsFreshness");

  let pages: FreshnessRow[] = [];
  let failed = false;

  try {
    // Every page, auto-paginated, as summary rows cut to the columns this page
    // shows. Nothing here reads a body: a full listing of a large wiki is tens
    // of megabytes, fetched and then serialized again into the client props.
    // The pages the wiki holds, as the Docs tree and Overview count them: a
    // tombstone kept for a deleted file is not a page and is no share of one.
    pages = (await listAllPages(id, { fields: "summary" })).filter((p) => p.freshness_status !== "tombstone").map(toFreshnessRow);
  } catch {
    failed = true;
  }

  const total = pages.length;

  const fresh = pages.filter((p) => p.freshness_status === "fresh").length;
  const stale = pages.filter((p) => p.freshness_status === "stale").length;
  const outdated = pages.filter((p) => p.freshness_status === "outdated").length;
  const freshPct = total > 0 ? Math.round((fresh / total) * 100) : 0;
  const behind = stale + outdated;

  return (
    <div className="flex flex-col h-full">
      <DocsHeader />

      <div className="min-h-0 flex-1 overflow-y-auto">
      {failed ? (
        <PageFrame maxWidth="wide">
          <ApiError title={t("loadErrorTitle")} message={t("loadErrorBody")} />
        </PageFrame>
      ) : (
      <PageFrame maxWidth="wide">
      {total > 0 && (
        <PageLede
          label={t("title")}
          value={`${freshPct}%`}
          unit={t("unit", { count: formatNumber(total) })}
          layout="beside"
        >
          <p>{behind > 0 ? t("behind", { count: behind }) : t("allFresh")}</p>
          <ProportionBar
            className="mt-4"
            label={t("title")}
            sort={false}
            segments={[
              { key: "fresh", label: t("fresh"), value: fresh, detail: formatNumber(fresh), color: "var(--color-fresh)" },
              { key: "stale", label: t("stale"), value: stale, detail: formatNumber(stale), color: "var(--color-stale)" },
              { key: "outdated", label: t("outdated"), value: outdated, detail: formatNumber(outdated), color: "var(--color-outdated)" },
            ]}
          />
        </PageLede>
      )}

      <HostedNudgeSlot candidates={[behind > 0 && "stale"]} repoId={id} />

      <FreshnessTableWithRegenerate pages={pages} repoId={id} />
      </PageFrame>
      )}
      </div>
    </div>
  );
}
