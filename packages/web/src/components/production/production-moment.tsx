"use client";

import useSWR from "swr";
import { useFormatter, useTranslations } from "next-intl";
import {
  PLUGIN_MARKS,
  PluginMark,
  isPluginMarkId,
  type PluginMarkId,
} from "@repowise-dev/ui/shared/plugin-mark";
import {
  StepEmpty,
  type StepEmptyLabels,
  type StepItem,
} from "@repowise-dev/ui/setup/step-states";
import { getRepoStats } from "@/lib/api/repos";
import { getCommitStats } from "@/lib/api/git";
import { getPerformanceOpportunities } from "@/lib/api/code-health";
import { useRepo } from "@/lib/hooks/use-repo";
import { HostedNudgeSlot } from "@/components/hosted/hosted-nudge-slot";
import { stepPrompt } from "@/components/setup/page-step";
import type { ProductionOffer } from "./production-state";

const QUIET = { revalidateOnFocus: false, shouldRetryOnError: false } as const;

/**
 * Catalog plugin ids whose mark has another id. Ceiling: the setup rows carry
 * the plugin id, not the catalog's `mark`; once the Setup payload serves the
 * catalog entry, read its `mark` instead of this table.
 */
const MARK_OF: Record<string, PluginMarkId> = {
  postgres: "postgresql",
  forge: "github",
};

function markOf(plugin: string): PluginMarkId | null {
  return MARK_OF[plugin] ?? (isPluginMarkId(plugin) ? plugin : null);
}

/** The plugin's mark, named by the mark's title (its id when it has no mark). */
function OfferMark({ plugin }: { plugin: string }) {
  const mark = markOf(plugin);
  return (
    <PluginMark
      mark={mark}
      title={mark ? PLUGIN_MARKS[mark].title : plugin}
      size={32}
    />
  );
}

interface Figure {
  key: string;
  value: number;
  text: string;
}

/**
 * What Repowise read from the repository on its own, from the reads other
 * pages already make: the graph, the history, and the causes code shape
 * finds. A figure that did not load, or reads zero, is left out.
 */
function useKnownNow(repoId: string): Figure[] | null {
  const t = useTranslations("views.production.moment");
  const { data: stats, error: statsError } = useSWR(
    `repo-stats:${repoId}`,
    () => getRepoStats(repoId),
    QUIET,
  );
  const { data: commits } = useSWR(
    `commit-stats:${repoId}`,
    () => getCommitStats(repoId),
    QUIET,
  );
  const { data: perf } = useSWR(
    `production-causes:${repoId}`,
    () => getPerformanceOpportunities(repoId, { limit: 1 }),
    QUIET,
  );
  if (!stats && !statsError) return null;
  const causes =
    perf?.scopes?.production ?? perf?.summary.context?.production ?? 0;
  const figures: Figure[] = [
    {
      key: "symbols",
      value: stats?.symbol_count ?? 0,
      text: t("symbols", { files: stats?.file_count ?? 0 }),
    },
    {
      key: "commits",
      value: commits?.total_commits ?? 0,
      text: t("commits", { fixes: commits?.fix_commit_count ?? 0 }),
    },
    { key: "causes", value: causes, text: t("causes") },
    {
      key: "entryPoints",
      value: stats?.entry_point_count ?? 0,
      text: t("entryPoints"),
    },
  ];
  return figures.filter((f) => f.value > 0);
}

/** A figure with the sentence that makes it meaningful, on a hairline list. */
function KnownNow({ repoId }: { repoId: string }) {
  const format = useFormatter();
  const figures = useKnownNow(repoId);
  if (!figures) return null;
  return (
    <dl className="divide-y divide-[var(--color-border-subtle)]">
      {figures.map((f) => (
        <div key={f.key} className="flex items-baseline gap-4 py-3 first:pt-0">
          <dt className="w-20 shrink-0 text-right font-mono text-lg tabular-nums text-[var(--color-text-primary)]">
            {format.number(f.value)}
          </dt>
          <dd className="min-w-0 text-[13px] leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
            {f.text}
          </dd>
        </div>
      ))}
    </dl>
  );
}

/**
 * The Production page with nothing stored from a running system: the moment
 * the static map meets it. Left, what Repowise knows from the code and its
 * history now; right, what connecting adds, one card per step this repository
 * gives a reason for, each with its agent prompt and command. One quiet
 * repowise.dev tip sits under the cards.
 */
export function ProductionMoment({
  repoId,
  offers,
}: {
  repoId: string;
  offers: readonly ProductionOffer[];
}) {
  const t = useTranslations("views.production.moment");
  const s = useTranslations("setup.step");
  const { repo } = useRepo(repoId);
  const repoName = repo?.name ?? repoId;
  const items: StepItem[] = offers.map((offer) => ({
    step: offer.step,
    prompt: () => stepPrompt(repoName, offer.step),
    verifyCommand: offer.verify,
    mark: offer.plugin ? <OfferMark plugin={offer.plugin} /> : undefined,
  }));
  const [first, ...more] = items;
  if (!first) return null;
  const labels: StepEmptyLabels = {
    copyPrompt: s("copyPrompt"),
    copied: s("copied"),
    showCommand: s("showCommand"),
    hideCommand: s("hideCommand"),
    dismiss: s("dismiss"),
    restore: () => s("hidden.production"),
    refresh: s("refresh"),
    previewHeading: t("knowsHeading"),
    stepHeading: t("addsHeading"),
    verify: t("verify"),
  };
  return (
    <StepEmpty
      {...first}
      more={more}
      labels={labels}
      preview={<KnownNow repoId={repoId} />}
      footer={
        <HostedNudgeSlot
          candidates={["plugins"]}
          text={s("hosted.plugins")}
          action={null}
          tone="neutral"
        />
      }
    />
  );
}
