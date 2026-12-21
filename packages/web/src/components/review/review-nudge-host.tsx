"use client";

import Link from "next/link";
import { useMemo } from "react";
import { useTranslations } from "next-intl";
import useSWR from "swr";
import { ReviewNudge, type ReviewNudgeCopy } from "@repowise-dev/ui/blast-radius";
import { listBlastRadiusChanges } from "@/lib/api/blast-radius";
import { reviewHref } from "@/lib/changes";

function useReviewNudgeCopy(): ReviewNudgeCopy {
  const t = useTranslations("overview.currentChange");
  return useMemo(
    () => ({
      uncommitted: (files) => (files == null ? t("uncommittedUnknown") : t("uncommitted", { files })),
      workingTree: t("workingTree"),
      currentBranch: t("currentBranch"),
      files: (count) => t("files", { count }),
      review: t("review"),
      reviewLabel: (name) => t("reviewLabel", { name }),
    }),
    [t],
  );
}

/**
 * The Overview's current-change row, right under the identity: the candidate
 * list only, fetched after paint, silent on failure. It lists without
 * reviewing the default change: a reader leaving for another change's link
 * would wait behind it.
 */
export function ReviewNudgeHost({ repoId }: { repoId: string }) {
  const copy = useReviewNudgeCopy();
  const { data } = useSWR(`blast-radius-changes:${repoId}`, () => listBlastRadiusChanges(repoId, { warm: false }).catch(() => null), {
    revalidateOnFocus: false,
  });
  // Until the list answers, the row's place is held, so the snapshot under it
  // does not jump down when a change turns up. A failed read answers null.
  if (data === undefined) return <div aria-hidden className="min-h-10" />;
  return <ReviewNudge data={data} href={(change) => reviewHref(repoId, { change })} LinkComponent={Link} copy={copy} />;
}
