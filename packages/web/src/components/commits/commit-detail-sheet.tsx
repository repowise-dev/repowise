"use client";

import { useState } from "react";
import Link from "next/link";
import useSWR from "swr";
import { useQueryState } from "nuqs";
import { Skeleton } from "@repowise-dev/ui/ui/skeleton";
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "@repowise-dev/ui/ui/sheet";
import { CommitDetailCard } from "@repowise-dev/ui/commits/commit-detail-card";
import { CommitEvents } from "@repowise-dev/ui/commits/commit-events";
import { fileEntityPath } from "@repowise-dev/ui/shared/entity";
import {
  AiPromptButton,
  AiPromptModal,
  buildChangeAiPrompt,
  buildCommitAiPrompt,
} from "@repowise-dev/ui/health";
import { getCommit } from "@/lib/api/git";
import { getRiskRange } from "@/lib/api/risk";
import { listEvents } from "@/lib/api/events";
import { commitFixPromptInput, commitReviewPromptInput } from "@/lib/commit-prompt";
import { useTranslations } from "next-intl";
import { useCommitLedeCopy, useHealthDeltaLabels } from "./history-labels";

/**
 * What the index run at this commit flagged, the important ones only. The
 * API filters by the full sha, so this mounts once the commit detail is in.
 */
function CommitEventsSection({ repoId, sha }: { repoId: string; sha: string }) {
  const t = useTranslations("commits.detail.events");
  const { data: events } = useSWR(
    `commit-events:${repoId}:${sha}`,
    () => listEvents(repoId, { commit: sha, important: true, limit: 50 }).then((r) => r.events),
    { revalidateOnFocus: false, shouldRetryOnError: false },
  );
  if (!events) return null;
  return (
    <CommitEvents
      events={events}
      labels={{
        title: t("title"),
        description: t("description"),
        repository: t("repository"),
        kind: (k) => (t.has(`kinds.${k}`) ? t(`kinds.${k}`) : k),
        severity: (sev) => t(`severities.${sev}`),
      }}
    />
  );
}

/**
 * The commit detail drawer, driven entirely by `?commit=`.
 *
 * Its own island so the list and the scatter can both open it without a
 * shared client parent: they write the query param, this reads it. That is
 * also what makes the deep link work: entity links from Overview and the file
 * pages land here with the sheet already open, and it survives a refresh.
 *
 * Its one filled action is the agent prompt: fix what the commit made worse
 * when it made something worse, otherwise review it.
 */
export function CommitDetailSheet({ repoId }: { repoId: string }) {
  const t = useTranslations("commits");
  const tList = useTranslations("views.commits");
  const healthLabels = useHealthDeltaLabels();
  const ledeCopy = useCommitLedeCopy();
  const [selectedSha, setSelectedSha] = useQueryState("commit");
  const [promptOpen, setPromptOpen] = useState(false);

  const { data: detail, isLoading } = useSWR(
    selectedSha ? `commit:${repoId}:${selectedSha}` : null,
    () => getCommit(repoId, selectedSha as string),
    { revalidateOnFocus: false },
  );

  // Only for the fix-density percentile, which needs live scoring. The file
  // list itself is stored, so a server with no checkout still renders it.
  // Scored as one commit rather than `sha^..sha`, so a root commit answers
  // too; the server memoizes the history walks per parent commit.
  const { data: range } = useSWR(
    selectedSha ? `commit-fixes:${repoId}:${selectedSha}` : null,
    () => getRiskRange(repoId, { head: selectedSha as string }),
    { revalidateOnFocus: false, shouldRetryOnError: false },
  );

  const fix = detail ? commitFixPromptInput(detail) : null;
  const copy = fix ? "fix" : "review";

  return (
    <>
      <Sheet
        open={selectedSha !== null}
        onOpenChange={(open) => !open && void setSelectedSha(null)}
      >
        <SheetContent side="right" className="w-full md:max-w-[680px]">
          <SheetHeader>
            <SheetTitle>{t("detail.title")}</SheetTitle>
          </SheetHeader>
          <div className="flex-1 overflow-y-auto px-4 pb-6">
            {isLoading || !detail ? (
              <div className="space-y-3 pt-2">
                <Skeleton className="h-24 w-full" />
                <Skeleton className="h-40 w-full" />
              </div>
            ) : (
              <CommitDetailCard
                className="pt-1"
                commit={detail}
                healthLabels={healthLabels}
                ledeCopy={ledeCopy}
                fileHref={(path) => `${fileEntityPath(`/repos/${repoId}`, path)}?tab=health`}
                openFileLabel={t("detail.openFile")}
                fixLabel={tList("fixMark")}
                LinkComponent={Link}
                action={
                  <AiPromptButton
                    label={t(`detail.${copy}PromptLabel`)}
                    onClick={() => setPromptOpen(true)}
                  />
                }
                fixPercentile={
                  range?.fix_history?.available ? range.fix_history.percentile : null
                }
              />
            )}
            {detail && <CommitEventsSection repoId={repoId} sha={detail.sha} />}
          </div>
        </SheetContent>
      </Sheet>

      <AiPromptModal
        open={promptOpen}
        onOpenChange={setPromptOpen}
        getPrompt={
          detail
            ? (flavor) =>
                fix
                  ? buildChangeAiPrompt({ change: fix, flavor })
                  : buildCommitAiPrompt({ commit: commitReviewPromptInput(detail), flavor })
            : null
        }
        filePath={detail ? detail.short_sha : null}
        chatContext={
          detail
            ? { kind: "commit", label: detail.short_sha, target: detail.sha, targetKind: "commit" }
            : undefined
        }
        title={t(`detail.${copy}PromptTitle`)}
        description={t(`detail.${copy}PromptDescription`)}
      />
    </>
  );
}
