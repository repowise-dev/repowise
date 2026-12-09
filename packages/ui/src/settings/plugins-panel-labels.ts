/** The plugins panel's copy; a host passes translations over these. */
export interface PluginsPanelLabels {
  sourcesTitle: string;
  pluginsTitle: string;
  ready: string;
  failed: string;
  notConfigured: string;
  /** Any other plugin status (`skipped`, `pending`). */
  status: (status: string) => string;
  settingsOf: (plugin: string) => string;
  set: string;
  notSet: string;
  /** A secret setting: only whether it is set, never a value. */
  secret: (set: boolean) => string;
  builtIn: string;
  fromPlugin: (plugin: string) => string;
  neverSynced: string;
  /** A sync that stored `batches` batches. */
  stored: (batches: number) => string;
  /** A sync that ended in `state` (`not_due`, `unavailable`, `refused`, `failed`). */
  syncState: (state: string) => string;
  /** With a `{time}` placeholder. */
  syncedAt: string;
  syncing: string;
  syncNow: string;
  syncNowAria: (source: string) => string;
  syncFailed: string;
  /** Catalog groups: suggested by this repo, the rest (`moreTitle` after suggested ones), connected. */
  suggestedTitle: string;
  availableTitle: string;
  moreTitle: string;
  connectedTitle: string;
  /** A catalog row's state (`not_installed`, `needs_settings`, `synced`, ...). */
  catalogState: (state: string) => string;
  /** Why the repo is suggested an entry, from the detector's evidence. */
  reason: (evidence: string) => string;
  copyPrompt: string;
  copyPromptFor: (title: string) => string;
  copied: string;
  copyFailed: string;
  /** The entry's own setup page. */
  setupGuide: string;
  /** Beside a missing secret: it is set in a terminal on purpose. */
  secretNote: string;
  /** Leads the verify command. */
  verifyWith: string;
  /** The toggle over a command with a placeholder such as `<value>`. */
  showCommand: string;
  hideCommand: string;
  /** Over a command with a placeholder: the person fills it in. */
  fillNote: string;
  buildTitle: string;
  buildBody: string;
  guide: string;
  buildStart: string;
}

export const DEFAULT_PLUGINS_PANEL_LABELS: PluginsPanelLabels = {
  sourcesTitle: "Sources",
  pluginsTitle: "Installed plugins",
  ready: "Ready",
  failed: "Failed",
  notConfigured: "Not configured",
  status: (status) => status.charAt(0).toUpperCase() + status.slice(1),
  settingsOf: (plugin) => `Settings of ${plugin}`,
  set: "set",
  notSet: "not set",
  secret: (set) => (set ? "secret, set" : "secret, not set"),
  builtIn: "Built in",
  fromPlugin: (plugin) => `From ${plugin}`,
  neverSynced: "Never synced",
  stored: (batches) => `Stored ${batches} ${batches === 1 ? "batch" : "batches"}`,
  syncState: (state) =>
    ({
      not_due: "Not due yet",
      unavailable: "Unavailable",
      refused: "Refused",
      failed: "Failed",
    })[state] ?? state,
  syncedAt: "{time}",
  syncing: "Syncing...",
  syncNow: "Sync now",
  syncNowAria: (source) => `Sync ${source} now`,
  syncFailed: "The sync didn't start.",
  suggestedTitle: "Suggested for this repository",
  availableTitle: "Plugins you can connect",
  moreTitle: "More plugins",
  connectedTitle: "Connected",
  catalogState: (state) =>
    ({
      not_installed: "Not installed",
      not_loaded: "Installed, did not load",
      needs_settings: "Needs a setting",
      not_applicable: "Nothing to read here",
      not_synced: "Ready for a first sync",
      synced: "Connected",
    })[state] ?? state,
  reason: (evidence) => `Found ${evidence}`,
  copyPrompt: "Copy prompt for your agent",
  copyPromptFor: (title) => `Copy prompt for your agent to connect ${title}`,
  copied: "Copied",
  copyFailed: "Couldn't copy",
  setupGuide: "Setup guide",
  secretNote:
    "Its secret is set in your terminal, on purpose, so the value never passes through this page or your agent.",
  verifyWith: "Then check it worked",
  showCommand: "Show command",
  hideCommand: "Hide command",
  fillNote: "Replace <value> with your own. Your agent asks you for it.",
  buildTitle: "Build your own plugin",
  buildBody:
    "A plugin feeds repowise what lives outside git, such as another issue tracker, production data or a team directory.",
  guide: "Read the plugin guide",
  buildStart: "Start one with",
};
