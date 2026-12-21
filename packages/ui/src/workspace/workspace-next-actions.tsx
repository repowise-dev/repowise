"use client";

import { useCallback, useState, type ElementType } from "react";
import type {
  ActionHorizonKey,
  NextAction,
  WorkspaceActionsResponse,
  WorkspaceRepoActions,
} from "@repowise-dev/types/actions";

import type { AiPromptFlavor } from "../health/ai-prompt-builder";
import { ActionDrawer } from "../overview/action-drawer";
import { ActionRow, renderActionTitle, useActionPrompt } from "../overview/next-actions";
import { OverviewSection } from "../overview/section";
import { Segmented } from "../shared/segmented";
import { formatNumber } from "../lib/format";

export interface WorkspaceNextActionsProps {
  data: WorkspaceActionsResponse;
  /** Where one repository's action points, given that repository's id. */
  hrefFor: (repoId: string, action: NextAction) => string | null;
  /** The repository's own Overview, where its full list lives. */
  repoHref: (repoId: string) => string;
  /** A file's page in a given repository. */
  fileHref?: ((repoId: string, path: string) => string | null) | undefined;
  /** Where cross-repository contract changes are listed. */
  contractsHref: string;
  /** An action's agent prompt as core renders it, given its repository's id. Omit to hide the prompt. */
  loadPrompt?:
    | ((repoId: string, action: NextAction, flavor: AiPromptFlavor) => Promise<string>)
    | undefined;
  LinkComponent?: ElementType | undefined;
}

function work(repo: WorkspaceRepoActions, horizon: ActionHorizonKey): number {
  return repo.horizons[horizon]?.total ?? 0;
}

function plural(n: number, noun: string): string {
  return `${formatNumber(n)} ${noun}${n === 1 ? "" : "s"}`;
}

/**
 * "Do next" for the whole workspace: the cross-repository actions first, then
 * each repository's lead actions under its name, most urgent repository first.
 * Each repository's rows are the same actions its own Overview shows, trimmed
 * to the two that lead, with a link to the rest.
 */
export function WorkspaceNextActions({
  data,
  hrefFor,
  repoHref,
  fileHref,
  contractsHref,
  loadPrompt,
  LinkComponent,
}: WorkspaceNextActionsProps) {
  const [horizon, setHorizon] = useState<ActionHorizonKey>(
    data.repos.some((r) => work(r, "week") > 0) ? "week" : "quarter",
  );
  const [opened, setOpened] = useState<{ action: NextAction; repoId: string } | null>(
    null,
  );
  const Link = LinkComponent ?? "a";
  const { openActionPrompt, promptModal } = useActionPrompt();
  const openedRepoId = opened?.repoId;
  const loadActionPrompt = useCallback(
    (action: NextAction, flavor: AiPromptFlavor) => loadPrompt!(openedRepoId!, action, flavor),
    [loadPrompt, openedRepoId],
  );

  const available = data.repos.filter((r) => r.status === "available");
  const withWork = available
    .filter((r) => work(r, horizon) > 0)
    .sort(
      (a, b) =>
        (b.horizons[horizon]?.by_tier.act_now ?? 0) - (a.horizons[horizon]?.by_tier.act_now ?? 0) ||
        work(b, horizon) - work(a, horizon),
    );
  const total = withWork.reduce((n, r) => n + work(r, horizon), 0) + data.cross_repo.length;
  const unavailable = data.repos.filter((r) => r.status === "unavailable");
  const window = horizon === "week" ? "this week" : "this quarter";

  const status =
    total === 0
      ? `Nothing stands out ${window} in ${formatNumber(available.length)} ${
          available.length === 1 ? "repository" : "repositories"
        }.`
      : `${plural(total, "thing")} worth doing ${window}, across ${plural(
          withWork.length + (data.cross_repo.length ? 1 : 0),
          "place",
        )}.`;

  // The item the open list leads with, so the folded heading still names it.
  const leadCross = data.cross_repo[0];
  const leadRepo = withWork[0];
  const leadAction = leadRepo?.horizons[horizon]?.actions[0];
  const lead = leadCross
    ? { title: leadCross.title, where: "across repositories" }
    : leadAction && leadRepo
      ? { title: leadAction.title, where: `in ${leadRepo.alias}` }
      : null;

  return (
    // Folded by default: on a workspace the list runs two actions per
    // repository and pushed the repositories themselves off the first screen.
    // The heading keeps the count and the lead item, so nothing is hidden
    // without saying what is behind it.
    <OverviewSection
      title="Do next"
      collapsible
      defaultOpen={false}
      // Folded-only: once open, the status line and the first row say the same.
      hint={
        <span className="[overflow-wrap:anywhere] group-open/section:hidden">
          {total === 0 ? (
            `Nothing stands out ${window}`
          ) : (
            <>
              {`${plural(total, "thing")} ${window}`}
              {lead && (
                <>
                  {" · top: "}
                  <span className="text-[var(--color-text-secondary)]">
                    {renderActionTitle(lead.title)}
                  </span>
                  {` ${lead.where}`}
                </>
              )}
            </>
          )}
        </span>
      }
    >
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <p className="max-w-[62ch] text-xs leading-relaxed text-[var(--color-text-tertiary)]">
          {status}
        </p>
        <Segmented
          label="Time frame"
          value={horizon}
          options={[
            { value: "week", label: "Week", hint: "What each repository's 7 days of commits up to its last indexed commit changed" },
            { value: "quarter", label: "Quarter", hint: "What the 90 days up to each repository's last indexed commit say is worth planning" },
          ]}
          onChange={setHorizon}
        />
      </div>
      <div className="flex flex-col gap-5">
        {data.cross_repo.length > 0 && (
          <div className="flex flex-col">
            <h3 className="pb-1 font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
              Across repositories
            </h3>
            <ul className="flex flex-col divide-y divide-[var(--color-border-default)]">
              {data.cross_repo.map((c) => (
                <li key={c.kind} className="py-3.5">
                  <p className="text-[15px] font-semibold leading-snug text-[var(--color-text-primary)]">
                    <Link
                      href={contractsHref}
                      className="rounded hover:text-[var(--color-accent-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
                    >
                      {renderActionTitle(c.title)}
                    </Link>
                  </p>
                  <p className="mt-1 max-w-[72ch] text-xs leading-relaxed text-[var(--color-text-secondary)]">
                    {c.impact}
                  </p>
                </li>
              ))}
            </ul>
          </div>
        )}

        {withWork.map((repo) => {
          const h = repo.horizons[horizon];
          const repoId = repo.repo_id!;
          return (
            <div key={repo.alias} className="flex flex-col">
              <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 pb-1">
                <h3 className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
                  {repo.alias}
                </h3>
                <Link
                  href={repoHref(repoId)}
                  className="rounded text-xs text-[var(--color-accent-primary)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
                >
                  {`All ${formatNumber(work(repo, horizon))} in ${repo.alias}`}
                </Link>
              </div>
              <ul className="flex flex-col divide-y divide-[var(--color-border-default)]">
                {(h?.actions ?? []).map((action) => (
                  <ActionRow
                    key={action.id}
                    action={action}
                    selected={opened?.action.id === action.id && opened.repoId === repoId}
                    onOpen={() => setOpened({ action, repoId })}
                    onPrompt={
                      loadPrompt
                        ? () => openActionPrompt(action, (a, flavor) => loadPrompt(repoId, a, flavor))
                        : undefined
                    }
                  />
                ))}
              </ul>
            </div>
          );
        })}

        {total === 0 && (
          <p className="text-sm text-[var(--color-text-secondary)]">
            Each repository's own Overview lists what it checked and why nothing came up.
          </p>
        )}

        {unavailable.length > 0 && (
          <p className="text-xs text-[var(--color-text-tertiary)]">
            {`Not included: ${unavailable.map((r) => `${r.alias} (${r.reason.replace(/\.$/, "").toLowerCase()})`).join(", ")}.`}
          </p>
        )}
      </div>

      <ActionDrawer
        action={opened?.action ?? null}
        onClose={() => setOpened(null)}
        evidenceHref={opened ? hrefFor(opened.repoId, opened.action) : null}
        fileHref={opened && fileHref ? (path) => fileHref(opened.repoId, path) : undefined}
        loadPrompt={loadPrompt ? loadActionPrompt : undefined}
        LinkComponent={LinkComponent}
        renderTitle={renderActionTitle}
      />
      {promptModal}
    </OverviewSection>
  );
}
