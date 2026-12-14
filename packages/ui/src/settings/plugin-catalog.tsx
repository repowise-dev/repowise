"use client";

import { useSettingsCopy } from "./settings-copy";

/**
 * The first-party plugin catalog as cards: what each plugin gives, why this
 * repository is suggested it, its state here, the agent prompt that connects
 * it and the commands a person runs instead. Rows come straight from
 * `repowise plugins --format json` (`available`), so the page and the CLI
 * never disagree.
 */

import * as React from "react";
import type { AvailableRow } from "@repowise-dev/types/generated/http";
import { AiPromptButton } from "../health/ai-prompt-button";
import { buildPluginAiPrompt } from "../health/ai-prompt-builder";
import { CommandLine, FillCommand, hasPlaceholder } from "../shared/command-line";
import { PluginMark } from "../shared/plugin-mark";
import { cn } from "../lib/cn";
import { SETTINGS_MICRO_LABEL } from "./settings-primitives";
import type { PluginsPanelLabels } from "./plugins-panel-labels";

/** Green for a working state, red for a broken one, neutral for a step not taken yet. */
export type Tone = "ok" | "neutral" | "warn" | "error";

const TONE_TEXT: Record<Tone, string> = {
  ok: "text-[var(--color-text-secondary)]",
  neutral: "text-[var(--color-text-tertiary)]",
  warn: "text-[var(--color-warning)]",
  error: "text-[var(--color-error)]",
};
const TONE_DOT: Record<Tone, string> = {
  ok: "bg-[var(--color-success)]",
  neutral: "bg-[var(--color-text-tertiary)]",
  warn: "bg-[var(--color-warning)]",
  error: "bg-[var(--color-error)]",
};

/** A dot and a word: a plugin, source or catalog state. */
export function StateMark({ tone, children }: { tone: Tone; children: React.ReactNode }) {
  return (
    <span className={cn("inline-flex items-center gap-1.5 text-xs", TONE_TEXT[tone])}>
      <span aria-hidden className={cn("h-1.5 w-1.5 shrink-0 rounded-full", TONE_DOT[tone])} />
      {children}
    </span>
  );
}

/** A step not taken is no warning: only a plugin that failed to load is marked. */
function catalogTone(state: string): Tone {
  if (state === "synced") return "ok";
  if (state === "not_loaded") return "error";
  return "neutral";
}

/** A step only the person runs: it reads a secret from a hidden prompt. */
const PERSON_RUNS_PREFIX = "repowise config set-secret ";

/** Suggested (the repo gives a reason) first, then the rest, then the connected ones. */
export function catalogGroups(rows: readonly AvailableRow[]) {
  const open = rows.filter((r) => r.state !== "synced");
  return {
    suggested: open.filter((r) => r.signal),
    available: open.filter((r) => !r.signal),
    connected: rows.filter((r) => r.state === "synced"),
  };
}

function CatalogCommands({ row, labels }: { row: AvailableRow; labels: PluginsPanelLabels }) {
  const command = row.next_command ?? `repowise plugins add ${row.id}`;
  const secret = (row.missing ?? []).some((m) => m.fix.startsWith(PERSON_RUNS_PREFIX));
  return (
    <div className="flex flex-col">
      {secret && (
        <p className="text-xs leading-relaxed text-[var(--color-text-tertiary)]">{labels.secretNote}</p>
      )}
      {hasPlaceholder(command) ? (
        <FillCommand
          commands={[command]}
          labels={{ show: labels.showCommand, hide: labels.hideCommand, note: labels.fillNote }}
        />
      ) : (
        <CommandLine command={command} />
      )}
      {row.verify !== command && (
        <>
          <p className="mt-2 text-xs text-[var(--color-text-tertiary)]">{labels.verifyWith}</p>
          <CommandLine command={row.verify} />
        </>
      )}
    </div>
  );
}

function CatalogCard({ row, labels }: { row: AvailableRow; labels: PluginsPanelLabels }) {
  const titleId = React.useId();
  const connected = row.state === "synced";
  const copy = useSettingsCopy();
  // Nothing to read here (a forge source with no GitHub or GitLab remote): no
  // agent step, only the source's own fix when it names one.
  const inapplicable = row.state === "not_applicable";
  const prompt = () =>
    buildPluginAiPrompt({
      title: row.title,
      unlocks: row.unlocks,
      evidence: row.signal?.evidence ?? null,
      command: row.next_command ?? `repowise plugins add ${row.id}`,
      verify: row.verify,
    });
  return (
    <li
      aria-labelledby={titleId}
      className="flex min-w-0 flex-col gap-3 rounded-lg border border-[var(--color-border-default)] bg-[var(--color-bg-surface)] p-4"
    >
      <div className="flex items-start gap-3">
        <PluginMark mark={row.mark} title={row.title} size={32} />
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
            <h4 id={titleId} className="text-sm font-medium text-[var(--color-text-primary)]">
              {row.id === "forge" ? copy("general.forge", row.title) : row.title}
            </h4>
            <StateMark tone={catalogTone(row.state)}>{labels.catalogState(row.state)}</StateMark>
          </div>
          {row.signal && (
            <p className="text-xs text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">
              {labels.reason(row.signal.evidence)}
            </p>
          )}
        </div>
      </div>
      <p className="text-[13px] leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
        {copy(`plugins.${row.id}`, row.unlocks)}
      </p>
      {inapplicable && row.next_command && <CommandLine command={row.next_command} />}
      {!connected && !inapplicable && (
        <>
          <AiPromptButton
            copyText={prompt}
            label={labels.copyPrompt}
            copiedLabel={labels.copied}
            failedLabel={labels.copyFailed}
            ariaLabel={labels.copyPromptFor(row.title)}
            className="self-start"
          />
          <CatalogCommands row={row} labels={labels} />
          <a
            href={row.docs}
            target="_blank"
            rel="noopener noreferrer"
            className="self-start text-xs text-[var(--color-text-secondary)] underline decoration-[var(--color-border-default)] underline-offset-2 hover:text-[var(--color-text-primary)]"
          >
            {labels.setupGuide}
          </a>
        </>
      )}
    </li>
  );
}

function CatalogGroup({
  title,
  rows,
  labels,
}: {
  title: string;
  rows: readonly AvailableRow[];
  labels: PluginsPanelLabels;
}) {
  if (rows.length === 0) return null;
  return (
    <section aria-label={title} className="flex flex-col gap-2">
      <h3 className={SETTINGS_MICRO_LABEL}>{title}</h3>
      <ul className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        {rows.map((r) => (
          <CatalogCard key={r.id} row={r} labels={labels} />
        ))}
      </ul>
    </section>
  );
}

/** The catalog's cards in three groups; nothing when the server sends no catalog. */
export function PluginCatalog({
  rows,
  labels,
}: {
  rows: readonly AvailableRow[];
  labels: PluginsPanelLabels;
}) {
  const { suggested, available, connected } = catalogGroups(rows);
  return (
    <>
      <CatalogGroup title={labels.suggestedTitle} rows={suggested} labels={labels} />
      <CatalogGroup
        title={suggested.length > 0 ? labels.moreTitle : labels.availableTitle}
        rows={available}
        labels={labels}
      />
      <CatalogGroup title={labels.connectedTitle} rows={connected} labels={labels} />
    </>
  );
}
