"use client";

import { Fragment, useId, useState } from "react";
import { useSWRConfig } from "swr";
import Link from "next/link";
import { useFormatter, useTranslations } from "next-intl";
import { Callout } from "@repowise-dev/ui/shared/callout";
import { Button } from "@repowise-dev/ui/ui/button";
import { Skeleton, SkeletonRegion } from "@repowise-dev/ui/ui/skeleton";
import { firstPrompts } from "@repowise-dev/ui/onboarding/first-prompts";
import { DecisionAgentHero } from "@repowise-dev/ui/decisions/decision-agent-prompts";
import { buildFinishSetupPrompt } from "@repowise-dev/ui/health/ai-prompt-builder";
import { setActionState } from "@/lib/api/actions";
import { tourHref } from "@/lib/tour";
import { SETTINGS_LINK, SettingsGroup, repoSettingsHref, type SettingsGroupId } from "@/components/settings/settings-groups";
import type { SetupResponse } from "@/lib/api/setup";
import { CopyQuestion } from "@/components/welcome/welcome-step-agent";
import { HostedTeamLine } from "./hosted-setup-card";
import { SetupRowView, useLinkedRow, useSetupText } from "./setup-row";
import { firstCallerName, type RungGroup, type SetupRow, type SetupView } from "./setup-rows";
import { useSetupControls } from "./setup-controls";
import { setupKey, useEvidenceStatus, useSetupData, useSetupView } from "./use-setup";

const MICRO = "font-mono text-[10px] uppercase tracking-[0.1em] text-[var(--color-text-tertiary)]";

/**
 * Where each row's control lives. Setup shows status and fixes; the switch or
 * button itself is on the settings page for its group, so it exists once.
 * The model row keeps its own button: it opens the model sheet, a flow that
 * also writes the docs, not a setting.
 */
const ROW_GROUP: Record<string, SettingsGroupId> = {
  agent: "agents",
  sync: "sync",
  rewrite: "sync",
  coverage: "coverage",
};

function SettingsLink({ repoId, group }: { repoId: string; group: SettingsGroupId }) {
  const t = useTranslations("setup");
  const tg = useTranslations("settings.groups");
  return (
    <Link href={repoSettingsHref(repoId, group)} className={SETTINGS_LINK}>
      {t("changeIn", { group: tg(`${group}.title`) })}
    </Link>
  );
}

/** The Setup page: what is set up for one repo, with one action per row. */
export function SetupPage({ repoId, repoName }: { repoId: string; repoName: string }) {
  const t = useTranslations("setup");
  const { data, error, isLoading, mutate } = useSetupData(repoId);
  const view = useSetupView(repoId, repoName, data, useEvidenceStatus(repoId));
  useLinkedRow(Boolean(view));

  if (!data || !view) {
    return (
      <SettingsGroup title={t("title")} description={t("loading")}>
        {error && !isLoading ? (
          <Callout tone="error" label={t("loadFailedLabel")} action={<Button size="sm" variant="outline" onClick={() => void mutate()}>{t("retry")}</Button>}>
            {t("loadFailed")}
          </Callout>
        ) : (
          <SetupSkeleton label={t("loading")} />
        )}
      </SettingsGroup>
    );
  }
  return <SetupLoaded repoId={repoId} repoName={repoName} setup={data} view={view} />;
}

function SetupSkeleton({ label }: { label: string }) {
  return (
    <SkeletonRegion label={label} className="flex flex-col gap-3">
      {Array.from({ length: 6 }, (_, i) => (
        <div key={i} className="grid grid-cols-1 gap-3 border-t border-[var(--color-border-default)] pt-3 sm:grid-cols-[124px_minmax(0,1fr)_auto]">
          <Skeleton className="h-4 w-20" />
          <div className="space-y-1.5">
            <Skeleton className="h-4 w-48 max-w-full" />
            <Skeleton className="h-3 w-full" />
          </div>
          <Skeleton className="h-7 w-28" />
        </div>
      ))}
    </SkeletonRegion>
  );
}

function SetupLoaded({
  repoId,
  repoName,
  setup,
  view,
}: {
  repoId: string;
  repoName: string;
  setup: SetupResponse;
  view: SetupView;
}) {
  const t = useTranslations("setup");
  const format = useFormatter();
  const controls = useSetupControls(repoId);
  const text = useSetupText();

  let description = t("loading");
  if (view.allDone) {
    description = t("doneLede", {
      agent: firstCallerName(setup) ?? t("yourAgent"),
      when: format.relativeTime(new Date(setup.calls.first_call_at ?? setup.setup?.first_call_at ?? Date.now())),
    });
  } else if (view.progress) {
    description = t("progress", { done: view.progress.done, total: view.progress.total });
  } else {
    description = text({ key: "unreadable.detail", values: { command: "repowise next" } });
  }

  const rows = (list: SetupRow[]) =>
    list.map((row) => (
      <SetupRowView
        key={row.id}
        row={row}
        action={
          ROW_GROUP[row.id] ? (
            <SettingsLink repoId={repoId} group={ROW_GROUP[row.id]!} />
          ) : (
            controls.actionFor(row)
          )
        }
      >
        {row.files?.length ? (
          <SkippedFiles files={row.files} />
        ) : row.id === "agent" && row.tone === "waiting" ? (
          <FirstQuestion repoName={repoName} />
        ) : null}
      </SetupRowView>
    ));

  return (
    <SettingsGroup title={view.allDone ? t("doneTitle") : t("title")} description={description}>
      {!setup.writes_allowed && (
        <Callout tone="info" label={t("writesOffLabel")}>
          {t("writesOff")}
        </Callout>
      )}
      {setup.setup?.offer === "finish_setup" && <FinishSetupHero repoId={repoId} setup={setup} />}
      <div>
        {view.rungs.map((group) => (
          <Fragment key={group.rung}>
            {group.key === "depth" && <HostedTeamLine onboarding={setup.onboarding} />}
            <RowGroup label={t(`rung.${group.key}`)} aside={<RungAside repoId={repoId} group={group} />}>
              {rows(group.rows)}
            </RowGroup>
          </Fragment>
        ))}
        {(view.maintenance.length > 0 || view.checksUnreadable) && (
          <RowGroup label={t("maintenance")}>
            {view.checksUnreadable && (
              <p className="border-t border-[var(--color-border-default)] py-3 text-xs text-[var(--color-text-tertiary)]">
                {text({ key: "unreadable.detail", values: { command: "repowise doctor" } })}
              </p>
            )}
            {rows(view.maintenance)}
          </RowGroup>
        )}
      </div>
      {controls.dialogs}
    </SettingsGroup>
  );
}

const ASIDE_LINK =
  "text-xs font-medium text-[var(--color-text-primary)] underline decoration-[var(--color-border-hover)] underline-offset-[3px] hover:decoration-[var(--color-text-primary)]";

/** A rung's heading aside: done, the tour on the map, every plugin on the running system. */
function RungAside({ repoId, group }: { repoId: string; group: RungGroup }) {
  const t = useTranslations("setup");
  const link =
    group.key === "map" ? (
      <Link href={tourHref(repoId)} className={ASIDE_LINK}>
        {t("tour")}
      </Link>
    ) : group.key === "running_system" ? (
      <Link href={repoSettingsHref(repoId, "plugins")} className={ASIDE_LINK}>
        {t("allPlugins")}
      </Link>
    ) : null;
  return (
    <span className="flex items-baseline gap-3">
      {/* A row on the rung that needs a look outranks "Done". */}
      {group.done && !group.rows.some((r) => r.tone === "attention") && <span className={MICRO}>{t("rungDone")}</span>}
      {link}
    </span>
  );
}

function RowGroup({
  label,
  aside,
  children,
}: {
  label: string;
  aside?: React.ReactNode;
  children: React.ReactNode;
}) {
  const headingId = useId();
  return (
    <section className="mt-6 first:mt-0" aria-labelledby={headingId}>
      <div className="mb-1 flex items-baseline justify-between gap-3">
        <h2 id={headingId} className={MICRO}>
          {label}
        </h2>
        {aside}
      </div>
      {children}
    </section>
  );
}

/**
 * The finish-setup pass, offered once an agent has called and steps are left
 * (the server's `offer`, which it makes at most once per repo). One copy
 * button; "Not now" dismisses it for this repo, as `repowise next --dismiss
 * setup` does.
 */
function FinishSetupHero({ repoId, setup }: { repoId: string; setup: SetupResponse }) {
  const t = useTranslations("setup.hero");
  const ts = useTranslations("setup");
  const format = useFormatter();
  const { mutate } = useSWRConfig();
  const [hidden, setHidden] = useState(false);
  if (hidden) return null;
  const firstCall = setup.setup?.first_call_at ?? setup.calls.first_call_at ?? null;
  const agent = firstCallerName(setup);
  const dismiss = async () => {
    setHidden(true);
    try {
      await setActionState(repoId, "setup", { state: "dismissed" });
      void mutate(setupKey(repoId));
    } catch {
      /* not saved: it stays hidden for this visit and may offer again */
    }
  };
  return (
    <DecisionAgentHero
      className="mb-6"
      prompt={{ kind: "finish_setup", text: buildFinishSetupPrompt(), count: setup.setup?.open ?? 0 }}
      eyebrow={
        firstCall
          ? t("eyebrow", {
              agent: agent ?? ts("yourAgent"),
              when: format.relativeTime(new Date(firstCall)),
            })
          : t("eyebrowNoCall")
      }
      heading={t("title")}
      description={t("body")}
      copyLabel={t("copy")}
      copiedLabel={t("copied")}
      failedLabel={t("copyFailed")}
      previewLines={3}
      footnote={t.rich("footnote", { code: (c) => <code className="font-mono">{c}</code> })}
      links={
        <button
          type="button"
          onClick={() => void dismiss()}
          className="font-medium text-[var(--color-text-primary)] underline decoration-[var(--color-border-hover)] underline-offset-[3px] hover:decoration-[var(--color-text-primary)]"
        >
          {t("notNow")}
        </button>
      }
    />
  );
}

/** A connected agent that has not called yet: the one question to ask it. */
function FirstQuestion({ repoName }: { repoName: string }) {
  const t = useTranslations("setup");
  const [prompt] = firstPrompts(repoName);
  return (
    <div className="mt-2 flex items-center justify-between gap-3 rounded-md border border-[var(--color-border-default)] py-1 pl-3 pr-1">
      <p className="min-w-0 py-1.5 text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
        <span className="font-medium text-[var(--color-text-primary)]">{t("askOne")}</span> {prompt}
      </p>
      <CopyQuestion text={prompt!} />
    </div>
  );
}

function SkippedFiles({ files }: { files: string[] }) {
  const t = useTranslations("setup");
  const [open, setOpen] = useState(false);
  return (
    <div className="mt-1">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="text-xs font-medium text-[var(--color-text-primary)] underline decoration-[var(--color-border-hover)] underline-offset-[3px]"
      >
        {open ? t("hideFiles") : t("showFiles")}
      </button>
      {open && (
        <ul className="mt-1.5 space-y-0.5 font-mono text-[11px] text-[var(--color-text-secondary)]">
          {files.map((f) => (
            <li key={f} className="[overflow-wrap:anywhere]">
              {f}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
