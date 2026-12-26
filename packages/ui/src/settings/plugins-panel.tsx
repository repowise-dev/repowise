"use client";

/**
 * The plugins of one repository, as `repowise plugins --format json` prints
 * them, as one list of rows. First the catalog (suggested, then the rest, then
 * connected), then the sources with their last sync and Sync now, then each
 * installed plugin's state, settings (secrets as set or not set, never a
 * value) and the command that finishes its setup, and last how to build your
 * own. Plain settings link to the host's settings editor, so this panel never
 * edits a value itself.
 */

import * as React from "react";
import type {
  PluginRow,
  PluginsResponse,
  SourceRow,
} from "@repowise-dev/types/generated/http";
import { CommandFold, CommandLine } from "../shared/command-line";
import { RelativeTime } from "../shared/relative-time";
import { DEFAULT_PLUGINS_PANEL_LABELS, type PluginsPanelLabels } from "./plugins-panel-labels";
import { foldLabels, PluginCatalog, PluginList, PluginListRow, RowNote } from "./plugin-catalog";
import { INLINE_LINK } from "../shared/link-styles";

/** In `syncing`: a sync of every configured source is running. */
export const ALL_SOURCES = "*";

export interface PluginsPanelProps {
  data: PluginsResponse;
  /** Start a sync of one source; the host refetches `data` to follow it. */
  onSync?: (source: string) => Promise<void>;
  /** Where a plain setting is edited, or null to show it unlinked. */
  settingHref?: (key: string) => string | null;
  /** The plugin guide, linked from "Build your own plugin". */
  guideHref: string;
  /** One quiet line under the catalog, e.g. a hosted tip. Never above it. */
  catalogExtra?: React.ReactNode;
  labels?: Partial<PluginsPanelLabels>;
}

function pluginState(row: PluginRow, labels: PluginsPanelLabels): string {
  if (row.status === "failed") return labels.failed;
  if (row.status !== "loaded") return labels.status(row.status);
  return row.configured === false ? labels.notConfigured : labels.ready;
}

/** Each setting a plugin reads and whether it is set; a secret never links to an editor. */
function PluginSettings({
  row,
  settingHref,
  labels,
}: {
  row: PluginRow;
  settingHref: PluginsPanelProps["settingHref"] | undefined;
  labels: PluginsPanelLabels;
}) {
  return (
    <ul className="mt-2 flex flex-col gap-1" aria-label={labels.settingsOf(row.name)}>
      {(row.settings ?? []).map((s) => {
        const href = s.secret ? null : (settingHref?.(s.key) ?? null);
        return (
          <li key={s.key} className="flex flex-wrap items-baseline gap-x-2 text-xs">
            <span className="min-w-0 font-mono text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
              {href ? (
                <a href={href} className="hover:underline">
                  {s.key}
                </a>
              ) : (
                s.key
              )}
            </span>
            <span className="text-[var(--color-text-tertiary)]">
              {s.secret ? labels.secret(s.set) : s.set ? labels.set : labels.notSet}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

function PluginItem({
  row,
  settingHref,
  labels,
}: {
  row: PluginRow;
  settingHref: PluginsPanelProps["settingHref"] | undefined;
  labels: PluginsPanelLabels;
}) {
  const seams = (row.seams ?? []).filter((s) => !s.startsWith("setting:"));
  return (
    <PluginListRow
      name={
        <span className="font-mono">
          {row.name}
          {row.version && (
            <>
              {" "}
              <span className="text-xs font-normal text-[var(--color-text-tertiary)]">{row.version}</span>
            </>
          )}
        </span>
      }
      state={pluginState(row, labels)}
      failed={row.status === "failed"}
      text={row.description}
      notes={
        <>
          {row.error && <RowNote>{row.error}</RowNote>}
          {seams.length > 0 && (
            <RowNote>
              <span className="font-mono">{seams.join(", ")}</span>
            </RowNote>
          )}
          {(row.settings ?? []).length > 0 && (
            <PluginSettings row={row} settingHref={settingHref} labels={labels} />
          )}
        </>
      }
      commands={
        row.next_command && (
          <CommandFold labels={foldLabels(labels)}>
            <CommandLine plain command={row.next_command} />
          </CommandFold>
        )
      }
    />
  );
}

/** What the last sync did and when, as grey words; the row marks a failed one. */
function LastSync({ source, labels }: { source: SourceRow; labels: PluginsPanelLabels }) {
  const last = source.last_sync;
  if (!last?.at) return labels.neverSynced;
  return (
    <span className="inline-flex flex-wrap gap-x-2">
      <span>
        {last.state === "stored" ? labels.stored(last.batches ?? 0) : labels.syncState(last.state ?? "failed")}
      </span>
      <RelativeTime date={last.at} template={labels.syncedAt} />
    </span>
  );
}

/** A sync that ended in one of these is no failure of the source. */
const QUIET_SYNC_STATES = new Set(["stored", "not_due", "unavailable"]);

function SourceItem({
  source,
  syncing,
  busy,
  onSync,
  labels,
}: {
  source: SourceRow;
  syncing: boolean;
  busy: boolean;
  onSync: ((source: string) => void) | undefined;
  labels: PluginsPanelLabels;
}) {
  const last = source.last_sync;
  const synced = <LastSync source={source} labels={labels} />;
  return (
    <PluginListRow
      name={<span className="font-mono">{source.source}</span>}
      state={!source.configured ? labels.notConfigured : syncing ? labels.syncing : synced}
      failed={
        source.configured && !syncing && Boolean(last?.at) && !QUIET_SYNC_STATES.has(last?.state ?? "failed")
      }
      // On a stored sync, the message is the source's note about it (a baseline, say).
      text={source.configured ? !syncing && last?.message : source.message}
      notes={
        <>
          <RowNote>
            <span className="font-mono">{source.seam}</span>{" "}
            {source.plugin ? labels.fromPlugin(source.plugin) : labels.builtIn}
          </RowNote>
          {/* What it stored stays in the index, so its last sync stays here too. */}
          {!source.configured && last?.at && <RowNote>{synced}</RowNote>}
        </>
      }
      action={
        source.configured &&
        onSync && (
          <button
            type="button"
            disabled={busy}
            onClick={() => onSync(source.source)}
            aria-label={labels.syncNowAria(source.source)}
            className={`rounded text-xs font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] disabled:cursor-not-allowed disabled:opacity-60 ${INLINE_LINK}`}
          >
            {labels.syncNow}
          </button>
        )
      }
      commands={
        !source.configured && (
          <CommandFold labels={foldLabels(labels)}>
            <CommandLine plain command={source.next_command} />
          </CommandFold>
        )
      }
    />
  );
}

function BuildYourOwn({ guideHref, labels }: { guideHref: string; labels: PluginsPanelLabels }) {
  return (
    <section
      aria-label={labels.buildTitle}
      className="border-t border-[var(--color-border-default)] pt-4"
    >
      <h3 className="text-sm font-medium text-[var(--color-text-primary)]">{labels.buildTitle}</h3>
      <p className="mt-1 max-w-[62ch] text-sm leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
        {labels.buildBody}{" "}
        <a href={guideHref} target="_blank" rel="noopener noreferrer" className={INLINE_LINK}>
          {labels.guide}
        </a>
      </p>
      <CommandFold labels={foldLabels(labels)}>
        <RowNote>{labels.buildStart}</RowNote>
        <CommandLine plain command="repowise plugins new <seam>" />
      </CommandFold>
    </section>
  );
}

/** Starts a sync through the host; which source is starting, and why it did not start. */
function useSyncAction(onSync: PluginsPanelProps["onSync"], fallbackError: string) {
  const [starting, setStarting] = React.useState<string | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const sync = onSync
    ? (source: string) => {
        setStarting(source);
        setError(null);
        onSync(source)
          .catch((e: unknown) => setError(e instanceof Error && e.message ? e.message : fallbackError))
          .finally(() => setStarting(null));
      }
    : undefined;
  return { sync, starting, error };
}

export function PluginsPanel({
  data,
  onSync,
  settingHref,
  guideHref,
  catalogExtra,
  labels: overrides,
}: PluginsPanelProps) {
  const labels = { ...DEFAULT_PLUGINS_PANEL_LABELS, ...overrides };
  const plugins = data.plugins ?? [];
  const sources = data.sources ?? [];
  const catalog = data.available ?? [];
  const syncing = new Set(data.syncing ?? []);
  const anySync = syncing.size > 0;
  const { sync, starting, error } = useSyncAction(onSync, labels.syncFailed);

  return (
    <div className="flex flex-col gap-6">
      {(error || data.sync_error) && (
        <p role="alert" className="text-xs text-[var(--color-error)]">
          {error ?? data.sync_error}
        </p>
      )}
      <PluginCatalog rows={catalog} labels={labels} />
      {catalogExtra}
      {sources.length > 0 && (
        <PluginList title={labels.sourcesTitle}>
          {sources.map((s) => (
            <SourceItem
              key={`${s.seam}:${s.source}`}
              source={s}
              syncing={syncing.has(s.source) || (syncing.has(ALL_SOURCES) && s.configured)}
              busy={anySync || starting !== null}
              onSync={sync}
              labels={labels}
            />
          ))}
        </PluginList>
      )}
      {plugins.length > 0 && (
        <PluginList title={labels.pluginsTitle}>
          {plugins.map((p) => (
            <PluginItem key={p.name} row={p} settingHref={settingHref} labels={labels} />
          ))}
        </PluginList>
      )}
      <BuildYourOwn guideHref={guideHref} labels={labels} />
    </div>
  );
}
