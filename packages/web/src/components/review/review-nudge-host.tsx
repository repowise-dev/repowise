"use client";

import Link from "next/link";
import { useMemo } from "react";
import { useTranslations } from "next-intl";
import useSWR from "swr";
import { ReviewNudge, type ReviewNudgeCopy } from "@repowise-dev/ui/blast-radius";
import type { ChangeCandidatesResponse } from "@repowise-dev/types/blast-radius";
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
 * list only, silent on failure. It lists without reviewing the default change:
 * a reader leaving for another change's link would wait behind it.
 *
 * `initial` is the server's read when it answered within the page's budget
 * (`null` for no list), so the row is settled in the first paint. Undefined,
 * the list is read after paint and the row may appear late.
 */
export function ReviewNudgeHost({
  repoId,
  initial,
}: {
  repoId: string;
  initial?: ChangeCandidatesResponse | null | undefined;
}) {
  const copy = useReviewNudgeCopy();
  const { data } = useSWR(`blast-radius-changes:${repoId}`, () => listBlastRadiusChanges(repoId, { warm: false }).catch(() => null), {
    revalidateOnFocus: false,
    ...(initial !== undefined ? { fallbackData: initial, revalidateOnMount: false } : {}),
  });
  return <ReviewNudge data={data} href={(change) => reviewHref(repoId, { change })} LinkComponent={Link} copy={copy} />;
}
