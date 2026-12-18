"use client";

import { useSettingsCopy } from "./settings-copy";

/**
 * The plugins of one repository, as `repowise plugins --format json` prints
 * them. First the catalog cards (suggested, then the rest, then connected),
 * then the sources with their last sync and a Sync now button, then each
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
import { CommandLine } from "../shared/command-line";
import { RelativeTime } from "../shared/relative-time";
import { Button } from "../ui/button";
import { SETTINGS_MICRO_LABEL, SettingsRow, SettingsRows } from "./settings-primitives";
import { DEFAULT_PLUGINS_PANEL_LABELS, type PluginsPanelLabels } from "./plugins-panel-labels";
import { PluginCatalog, StateMark, type Tone } from "./plugin-catalog";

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
  /** One quiet line under the catalog cards, e.g. a hosted tip. Never above them. */
  catalogExtra?: React.ReactNode;
  labels?: Partial<PluginsPanelLabels>;
}

function pluginState(row: PluginRow, labels: PluginsPanelLabels): { tone: Tone; word: string } {
  if (row.status === "failed") return { tone: "error", word: labels.failed };
  if (row.status !== "loaded") return { tone: "warn", word: labels.status(row.status) };
  // A setting not given yet is a step left, not a warning.
  if (row.configured === false) return { tone: "neutral", word: labels.notConfigured };
  return { tone: "ok", word: labels.ready };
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
  const state = pluginState(row, labels);
  const seams = (row.seams ?? []).filter((s) => !s.startsWith("setting:"));
  const settings = row.settings ?? [];
  return (
    <SettingsRow
      label={
        <span className="inline-flex items-baseline gap-2">
          <span className="font-mono">{row.name}</span>
          {row.version && (
            <span className="font-mono text-xs font-normal text-[var(--color-text-tertiary)]">
              {row.version}
            </span>
          )}
        </span>
      }
      hint={
        row.description || seams.length > 0 ? (
          <span className="flex flex-col gap-0.5">
            {row.description && <span>{row.description}</span>}
            {seams.length > 0 && <span className="font-mono">{seams.join(", ")}</span>}
          </span>
        ) : undefined
      }
    >
      <div className="flex flex-col gap-2">
        <StateMark tone={state.tone}>{state.word}</StateMark>
        {row.error && (
          <p className="text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">{row.error}</p>
        )}
        {settings.length > 0 && (
          <ul className="flex flex-col gap-1" aria-label={labels.settingsOf(row.name)}>
            {settings.map((s) => {
              const href = s.secret ? null : (settingHref?.(s.key) ?? null);
              return (
                <li key={s.key} className="flex flex-wrap items-baseline gap-x-2 text-xs">
                  {href ? (
                    <a
                      href={href}
                      className="font-mono text-[var(--color-accent-primary)] hover:underline"
                    >
                      {s.key}
                    </a>
                  ) : (
                    <span className="font-mono text-[var(--color-text-primary)]">{s.key}</span>
                  )}
                  <span className="text-[var(--color-text-tertiary)]">
                    {s.secret ? labels.secret(s.set) : s.set ? labels.set : labels.notSet}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
        {row.next_command && <CommandLine command={row.next_command} />}
      </div>
    </SettingsRow>
  );
}

function LastSync({ source, labels }: { source: SourceRow; labels: PluginsPanelLabels }) {
  const last = source.last_sync;
  if (!last?.at) {
    return <p className="text-xs text-[var(--color-text-tertiary)]">{labels.neverSynced}</p>;
  }
  const stored = last.state === "stored";
  // Nothing due yet is no failure: a plain word, like a stored sync.
  const notDue = last.state === "not_due";
  return (
    <div className="flex flex-col gap-1">
      <span className="inline-flex flex-wrap items-center gap-x-2 text-xs text-[var(--color-text-tertiary)]">
        {stored ? (
          <span>{labels.stored(last.batches ?? 0)}</span>
        ) : notDue ? (
          <span>{labels.syncState("not_due")}</span>
        ) : (
          <StateMark tone={last.state === "unavailable" ? "warn" : "error"}>
            {labels.syncState(last.state ?? "failed")}
          </StateMark>
        )}
        <RelativeTime date={last.at} template={labels.syncedAt} />
      </span>
      {/* On a stored sync, the message is the source's note about it (a baseline, say). */}
      {last.message && (
        <p className="text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">{last.message}</p>
      )}
    </div>
  );
}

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
  const copy = useSettingsCopy();
  const noRemote = source.source === "forge" && source.next_command === "git remote add origin <url>";
  return (
    <SettingsRow
      label={<span className="font-mono">{source.source}</span>}
      hint={
        <span className="inline-flex flex-wrap gap-x-2">
          <span className="font-mono">{source.seam}</span>
          <span>{source.plugin ? labels.fromPlugin(source.plugin) : labels.builtIn}</span>
        </span>
      }
    >
      <div className="flex flex-col gap-2">
        {source.configured ? (
          <div className="flex flex-wrap items-start justify-between gap-3">
            {syncing ? (
              <p className="text-xs text-[var(--color-text-secondary)]">{labels.syncing}</p>
            ) : (
              <LastSync source={source} labels={labels} />
            )}
            {onSync && (
              <Button
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={() => onSync(source.source)}
                aria-label={labels.syncNowAria(source.source)}
              >
                {labels.syncNow}
              </Button>
            )}
          </div>
        ) : (
          <>
            <StateMark tone="neutral">{labels.notConfigured}</StateMark>
            {source.message && (
              <p className="text-xs text-[var(--color-text-secondary)]">{noRemote ? copy("general.noRemote", source.message) : source.message}</p>
            )}
            <CommandLine command={source.next_command} />
            {/* What it stored stays in the index, so its last sync stays here too. */}
            {source.last_sync?.at && <LastSync source={source} labels={labels} />}
          </>
        )}
      </div>
    </SettingsRow>
  );
}

function BuildYourOwn({ guideHref, labels }: { guideHref: string; labels: PluginsPanelLabels }) {
  return (
    <section
      aria-label={labels.buildTitle}
      className="flex flex-col gap-2 border-t border-[var(--color-border-default)] pt-4"
    >
      <h3 className="text-sm font-medium text-[var(--color-text-primary)]">{labels.buildTitle}</h3>
      <p className="max-w-[62ch] text-xs leading-relaxed text-[var(--color-text-tertiary)]">
        {labels.buildBody}{" "}
        <a
          href={guideHref}
          target="_blank"
          rel="noopener noreferrer"
          className="text-[var(--color-accent-primary)] hover:underline"
        >
          {labels.guide}
        </a>
      </p>
      <p className="text-xs text-[var(--color-text-tertiary)]">{labels.buildStart}</p>
      <CommandLine command="repowise plugins new <seam>" />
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
        <section aria-label={labels.sourcesTitle} className="flex flex-col gap-1">
          <h3 className={SETTINGS_MICRO_LABEL}>{labels.sourcesTitle}</h3>
          <SettingsRows>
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
          </SettingsRows>
        </section>
      )}
      {plugins.length > 0 && (
        <section aria-label={labels.pluginsTitle} className="flex flex-col gap-1">
          <h3 className={SETTINGS_MICRO_LABEL}>{labels.pluginsTitle}</h3>
          <SettingsRows>
            {plugins.map((p) => (
              <PluginItem key={p.name} row={p} settingHref={settingHref} labels={labels} />
            ))}
          </SettingsRows>
        </section>
      )}
      <BuildYourOwn guideHref={guideHref} labels={labels} />
    </div>
  );
}
