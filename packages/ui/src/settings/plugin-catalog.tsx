"use client";

/**
 * The first-party plugin catalog as one list: what each plugin gives, why this
 * repository is suggested it, its state here and the agent prompt that connects
 * it, with the commands a person runs instead folded under it. Rows come
 * straight from `repowise plugins --format json` (`available`), so the page and
 * the CLI never disagree.
 */

import * as React from "react";
import type { AvailableRow } from "@repowise-dev/types/generated/http";
import { AiPromptButton } from "../health/ai-prompt-button";
import { buildPluginAiPrompt } from "../health/ai-prompt-builder";
import { CommandFold, CommandLine, hasPlaceholder } from "../shared/command-line";
import { PluginMark } from "../shared/plugin-mark";
import { SETTINGS_MICRO_LABEL } from "./settings-primitives";
import type { PluginsPanelLabels } from "./plugins-panel-labels";
import { ACTION_LINK } from "../shared/link-styles";

/** The toggle labels of a row's folded commands. */
export function foldLabels(labels: PluginsPanelLabels) {
  return { show: labels.showCommand, hide: labels.hideCommand };
}

/** A small line under a row's sentence, or over its commands. */
export function RowNote({ children }: { children: React.ReactNode }) {
  return (
    <p className="mt-1 text-xs leading-relaxed text-[var(--color-text-tertiary)] [overflow-wrap:anywhere] [text-wrap:pretty]">
      {children}
    </p>
  );
}

/**
 * One row of the page: a plugin, a source. The state is a grey word beside the
 * name, red only when something `failed`. The action sits on the right, and
 * under the text on a phone, above the folded commands.
 */
export function PluginListRow({
  mark,
  name,
  state,
  failed = false,
  text,
  notes,
  action,
  commands,
}: {
  mark?: React.ReactNode;
  name: React.ReactNode;
  state: React.ReactNode;
  failed?: boolean;
  text?: React.ReactNode;
  notes?: React.ReactNode;
  action?: React.ReactNode;
  commands?: React.ReactNode;
}) {
  const nameId = React.useId();
  return (
    <li
      aria-labelledby={nameId}
      className="group flex gap-3 border-t border-[var(--color-border-default)] py-4"
    >
      {mark}
      <div className="grid min-w-0 flex-1 grid-cols-[minmax(0,1fr)] sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-x-8">
        <div className="min-w-0">
          <div className="flex flex-wrap items-baseline gap-x-2.5">
            <h4
              id={nameId}
              className="min-w-0 text-sm font-medium text-[var(--color-text-primary)] [overflow-wrap:anywhere]"
            >
              {name}
            </h4>
            <span
              className={`text-xs ${failed ? "text-[var(--color-error)]" : "text-[var(--color-text-tertiary)]"}`}
            >
              {state}
            </span>
          </div>
          {text && (
            <p className="mt-1 max-w-[62ch] text-sm leading-relaxed text-[var(--color-text-secondary)] [overflow-wrap:anywhere] [text-wrap:pretty]">
              {text}
            </p>
          )}
          {notes}
        </div>
        {action && <div className="mt-2 sm:row-span-2 sm:mt-0.5">{action}</div>}
        {commands && <div className="min-w-0 sm:col-start-1">{commands}</div>}
      </div>
    </li>
  );
}

/** A titled run of rows. */
export function PluginList({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section aria-label={title}>
      <h3 className={`${SETTINGS_MICRO_LABEL} mb-2`}>{title}</h3>
      <ul>{children}</ul>
    </section>
  );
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
    <CommandFold labels={foldLabels(labels)}>
      {secret && <RowNote>{labels.secretNote}</RowNote>}
      {hasPlaceholder(command) && <RowNote>{labels.fillNote}</RowNote>}
      <CommandLine plain command={command} />
      {row.verify !== command && (
        <>
          <RowNote>{labels.verifyWith}</RowNote>
          <CommandLine plain command={row.verify} />
        </>
      )}
      <p className="mt-2 text-xs">
        <a href={row.docs} target="_blank" rel="noopener noreferrer" className={ACTION_LINK}>
          {labels.setupGuide}
        </a>
      </p>
    </CommandFold>
  );
}

function CatalogRow({ row, labels }: { row: AvailableRow; labels: PluginsPanelLabels }) {
  // Nothing to read here (a forge source with no GitHub or GitLab remote): no
  // agent step, only the source's own fix when it names one.
  const inapplicable = row.state === "not_applicable";
  const connectable = row.state !== "synced" && !inapplicable;
  const prompt = () =>
    buildPluginAiPrompt({
      title: row.title,
      unlocks: row.unlocks,
      evidence: row.signal?.evidence ?? null,
      command: row.next_command ?? `repowise plugins add ${row.id}`,
      verify: row.verify,
    });
  return (
    <PluginListRow
      mark={<PluginMark plain mark={row.mark} title={row.title} size={20} />}
      name={row.title}
      state={labels.catalogState(row.state)}
      failed={row.state === "not_loaded"}
      text={row.unlocks}
      notes={row.signal && <RowNote>{labels.reason(row.signal.evidence)}</RowNote>}
      action={
        connectable && (
          <AiPromptButton
            variant="link"
            copyText={prompt}
            label={labels.copyPrompt}
            copiedLabel={labels.copied}
            failedLabel={labels.copyFailed}
            ariaLabel={labels.copyPromptFor(row.title)}
          />
        )
      }
      commands={
        connectable ? (
          <CatalogCommands row={row} labels={labels} />
        ) : inapplicable && row.next_command ? (
          <CommandFold labels={foldLabels(labels)}>
            <CommandLine plain command={row.next_command} />
          </CommandFold>
        ) : null
      }
    />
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
    <PluginList title={title}>
      {rows.map((r) => (
        <CatalogRow key={r.id} row={r} labels={labels} />
      ))}
    </PluginList>
  );
}

/** The catalog in three groups; nothing when the server sends no catalog. */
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
