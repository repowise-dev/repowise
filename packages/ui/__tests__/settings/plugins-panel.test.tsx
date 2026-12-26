import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import type { AvailableRow, PluginsResponse } from "@repowise-dev/types/generated/http";
import { ALL_SOURCES, PluginsPanel } from "../../src/settings/plugins-panel.js";
import { catalogGroups } from "../../src/settings/plugin-catalog.js";

const data: PluginsResponse = {
  api_version: 1,
  plugins: [
    {
      name: "pgstat",
      source: "entry point",
      target: "repowise_pgstat:register",
      status: "loaded",
      error: null,
      seams: ["evidence-source:pgstat", "setting:plugins.pgstat.db", "setting:REPOWISE_PLUGIN_PGSTAT_TOKEN"],
      version: "0.2.0",
      description: "Postgres statement stats for repowise.",
      configured: false,
      missing: [{ key: "REPOWISE_PLUGIN_PGSTAT_TOKEN", fix: "repowise config set-secret REPOWISE_PLUGIN_PGSTAT_TOKEN" }],
      settings: [
        { key: "plugins.pgstat.db", env: "REPOWISE_PLUGIN_PGSTAT_DB", secret: false, set: true },
        { key: "REPOWISE_PLUGIN_PGSTAT_TOKEN", env: "REPOWISE_PLUGIN_PGSTAT_TOKEN", secret: true, set: false },
      ],
      next_command: "repowise config set-secret REPOWISE_PLUGIN_PGSTAT_TOKEN",
    },
    {
      name: "broken",
      source: "env",
      target: "broken_mod",
      status: "failed",
      error: "ImportError: no module named broken_mod",
      seams: [],
      next_command: "repowise plugins check",
    },
  ],
  sources: [
    {
      source: "forge",
      seam: "issue-source",
      plugin: null,
      configured: true,
      next_command: "repowise sources sync --source forge",
      last_sync: {
        at: "2026-11-28T10:00:00+00:00",
        state: "stored",
        stored_at: "2026-11-28T10:00:00+00:00",
        batches: 3,
        message: null,
      },
    },
    {
      source: "pgstat",
      seam: "evidence-source",
      plugin: "pgstat",
      configured: false,
      message: "needs REPOWISE_PLUGIN_PGSTAT_TOKEN",
      next_command: "repowise config set-secret REPOWISE_PLUGIN_PGSTAT_TOKEN",
      last_sync: null,
    },
  ],
  syncing: [],
  sync_error: null,
};

const sentry: AvailableRow = {
  id: "sentry",
  title: "Sentry",
  package: "repowise-sentry",
  unlocks: "Each production error names the function it was raised in.",
  state: "needs_settings",
  signal: { detector: "error_reporter:sentry", evidence: "sentry-sdk in requirements.txt" },
  missing: [
    {
      key: "REPOWISE_PLUGIN_SENTRY_TOKEN",
      env: "REPOWISE_PLUGIN_SENTRY_TOKEN",
      fix: "repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN",
    },
  ],
  next_command: "repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN",
  verify: "repowise sources sync --source sentry",
  docs: "https://docs.repowise.dev/plugins",
  mark: "sentry",
};
const linear: AvailableRow = {
  ...sentry,
  id: "linear",
  title: "Linear",
  package: "repowise-linear",
  unlocks: "A commit tied to a Linear bug counts as a fix.",
  state: "not_installed",
  signal: null,
  missing: [],
  next_command: "repowise plugins add linear",
  verify: "repowise sources sync --source linear",
  mark: "linear",
};
const forge: AvailableRow = {
  ...linear,
  id: "forge",
  title: "GitHub or GitLab issues",
  package: null,
  unlocks: "A commit linked to a bug issue counts as a fix.",
  state: "synced",
  signal: { detector: "forge_remote", evidence: "remote on github.com" },
  next_command: null,
  verify: "repowise sources sync --source forge",
  mark: "github",
};
const catalog = { ...data, available: [forge, linear, sentry] };

const showCommands = (row: HTMLElement) =>
  fireEvent.click(within(row).getByRole("button", { name: "Show commands" }));

describe("PluginsPanel", () => {
  it("shows each plugin's state, settings without values, and the command to finish setup", () => {
    render(
      <PluginsPanel
        data={data}
        guideHref="/guide"
        settingHref={(key) => `/settings/all?q=${key}`}
      />,
    );
    expect(screen.getByText("0.2.0")).toBeInTheDocument();
    expect(screen.getByText("Postgres statement stats for repowise.")).toBeInTheDocument();
    expect(screen.getAllByText("Not configured").length).toBeGreaterThan(0);
    expect(screen.getByText("Failed")).toBeInTheDocument();
    expect(screen.getByText("ImportError: no module named broken_mod")).toBeInTheDocument();
    // A plain setting links to the settings editor; a secret never does.
    expect(screen.getByRole("link", { name: "plugins.pgstat.db" })).toHaveAttribute(
      "href",
      "/settings/all?q=plugins.pgstat.db",
    );
    expect(screen.queryByRole("link", { name: "REPOWISE_PLUGIN_PGSTAT_TOKEN" })).toBeNull();
    expect(screen.getByText("secret, not set")).toBeInTheDocument();
    expect(screen.queryByText("repowise plugins check")).toBeNull();
    const installed = screen.getByRole("region", { name: "Installed plugins" });
    within(installed).getAllByRole("button", { name: "Show commands" }).forEach((b) => fireEvent.click(b));
    expect(screen.getByText("repowise config set-secret REPOWISE_PLUGIN_PGSTAT_TOKEN")).toBeInTheDocument();
    expect(screen.getByText("repowise plugins check")).toBeInTheDocument();
    expect(screen.queryByText("No plugins installed")).toBeNull();
  });

  it("lists built-in sources with their last sync and syncs one on click", async () => {
    const onSync = vi.fn().mockResolvedValue(undefined);
    render(<PluginsPanel data={data} guideHref="/guide" onSync={onSync} />);
    expect(screen.getByText("Built in")).toBeInTheDocument();
    expect(screen.getByText("Stored 3 batches")).toBeInTheDocument();
    // Only a configured source can sync.
    const buttons = screen.getAllByRole("button", { name: /Sync .* now/ });
    expect(buttons).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Sync forge now" }));
    await waitFor(() => expect(onSync).toHaveBeenCalledWith("forge"));
  });

  it("shows the note a stored sync carries, and a sync with nothing due as no failure", () => {
    const baseline = {
      ...data.sources![0]!,
      source: "postgres",
      seam: "evidence-source",
      last_sync: {
        ...data.sources![0]!.last_sync!,
        batches: 1,
        message: "First sync, so this run is the baseline.",
      },
    };
    const waiting = {
      ...baseline,
      source: "later",
      last_sync: {
        ...baseline.last_sync,
        state: "not_due",
        batches: 0,
        message: "next window due in 7 h, after 2026-12-05 18:00 UTC",
      },
    };
    render(<PluginsPanel data={{ ...data, sources: [baseline, waiting] }} guideHref="/guide" />);
    expect(screen.getByText("Stored 1 batch")).toBeInTheDocument();
    expect(screen.getByText("First sync, so this run is the baseline.")).toBeInTheDocument();
    expect(screen.getByText("Not due yet")).toBeInTheDocument();
    expect(screen.getByText(/next window due in 7 h/)).toBeInTheDocument();
  });

  it("keeps a source's last sync once it is no longer configured", () => {
    const unset = {
      ...data.sources![0]!,
      configured: false,
      message: "needs REPOWISE_PLUGIN_FORGE_TOKEN",
      next_command: "repowise config set-secret REPOWISE_PLUGIN_FORGE_TOKEN",
    };
    render(<PluginsPanel data={{ ...data, sources: [unset] }} guideHref="/guide" />);
    expect(screen.getAllByText("Not configured").length).toBeGreaterThan(0);
    expect(screen.getByText("Stored 3 batches")).toBeInTheDocument();
  });

  it("shows a running sync and disables Sync now until it ends", () => {
    render(
      <PluginsPanel data={{ ...data, syncing: [ALL_SOURCES] }} guideHref="/guide" onSync={vi.fn()} />,
    );
    expect(screen.getByText("Syncing...")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sync forge now" })).toBeDisabled();
  });

  it("reports a sync that did not run", () => {
    render(
      <PluginsPanel
        data={{ ...data, sync_error: "This repository has no index to store into." }}
        guideHref="/guide"
      />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("no index");
  });

  it("with no plugin installed, keeps built-in sources and ends on how to build one", () => {
    render(
      <PluginsPanel data={{ ...data, plugins: [], sources: data.sources!.slice(0, 1) }} guideHref="/guide" />,
    );
    expect(screen.getByText("forge")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Installed plugins" })).toBeNull();
    const build = screen.getByRole("region", { name: "Build your own plugin" });
    expect(within(build).getByRole("link", { name: "Read the plugin guide" })).toHaveAttribute(
      "href",
      "/guide",
    );
    showCommands(build);
    expect(within(build).getByText("repowise plugins new <seam>")).toBeInTheDocument();
  });

  it("marks a plugin or source with a setting left as a quiet step, never a warning", () => {
    render(<PluginsPanel data={data} guideHref="/guide" />);
    for (const word of screen.getAllByText("Not configured")) {
      expect(word.className).toContain("text-tertiary");
      expect(word.className).not.toContain("warning");
    }
  });
});

describe("PluginsPanel catalog", () => {
  it("groups suggested rows first, then the rest, then connected", () => {
    const groups = catalogGroups([forge, linear, sentry]);
    expect(groups.suggested.map((r) => r.id)).toEqual(["sentry"]);
    expect(groups.available.map((r) => r.id)).toEqual(["linear"]);
    expect(groups.connected.map((r) => r.id)).toEqual(["forge"]);

    render(<PluginsPanel data={catalog} guideHref="/guide" />);
    const titles = screen
      .getAllByRole("region")
      .map((r) => r.getAttribute("aria-label"))
      .filter(Boolean);
    expect(titles.slice(0, 3)).toEqual(["Suggested for this repository", "More plugins", "Connected"]);
    // The catalog leads; installed plugins and building your own come after it.
    expect(titles.indexOf("Installed plugins")).toBeGreaterThan(2);
    expect(titles.at(-1)).toBe("Build your own plugin");
  });

  it("shows a row's mark, reason, payoff and state, with its commands and guide folded", () => {
    render(<PluginsPanel data={catalog} guideHref="/guide" />);
    const card = screen.getByRole("listitem", { name: "Sentry" });
    expect(within(card).getByRole("img", { name: "Sentry" })).toBeInTheDocument();
    expect(within(card).getByText("Found sentry-sdk in requirements.txt")).toBeInTheDocument();
    expect(within(card).getByText(sentry.unlocks)).toBeInTheDocument();
    expect(within(card).getByText("Needs a setting")).toBeInTheDocument();
    expect(within(card).queryByText(/repowise /)).toBeNull();
    expect(within(card).queryByRole("link")).toBeNull();
    showCommands(card);
    // A missing secret is set in the terminal, on purpose.
    expect(within(card).getByText(/set in your terminal, on purpose/)).toBeInTheDocument();
    expect(
      within(card).getByText("repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN"),
    ).toBeInTheDocument();
    expect(within(card).getByText("repowise sources sync --source sentry")).toBeInTheDocument();
    expect(within(card).queryByText(/export /)).toBeNull();
    expect(within(card).getByRole("link", { name: "Setup guide" })).toHaveAttribute("href", sentry.docs);
  });

  it("says who fills in a command with a placeholder", () => {
    const needsOrg = { ...sentry, next_command: "repowise config set plugins.sentry.org '<value>'" };
    render(<PluginsPanel data={{ ...catalog, available: [needsOrg] }} guideHref="/guide" />);
    const card = within(screen.getByRole("listitem", { name: "Sentry" }));
    expect(card.queryByText(needsOrg.next_command)).toBeNull();
    fireEvent.click(card.getByRole("button", { name: "Show commands" }));
    expect(card.getByText(/Replace <value> with your own/)).toBeInTheDocument();
    expect(card.getByText(needsOrg.next_command)).toBeInTheDocument();
  });

  it("keeps the same hooks across a full catalog, an empty one and back", () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    const { rerender } = render(<PluginsPanel data={catalog} guideHref="/guide" />);
    rerender(<PluginsPanel data={{ ...data, available: [], plugins: [], sources: [] }} guideHref="/guide" />);
    rerender(<PluginsPanel data={catalog} guideHref="/guide" />);
    expect(errors.mock.calls.flat().map(String).filter((m) => /hooks/i.test(m))).toEqual([]);
    expect(screen.getByRole("listitem", { name: "Sentry" })).toBeInTheDocument();
  });

  it("falls back to the install command and keeps connected rows free of actions", () => {
    const bare = { ...linear, next_command: null };
    render(<PluginsPanel data={{ ...catalog, available: [bare, forge] }} guideHref="/guide" />);
    const card = screen.getByRole("listitem", { name: "Linear" });
    showCommands(card);
    expect(within(card).getByText("repowise plugins add linear")).toBeInTheDocument();
    expect(within(card).queryByText(/set in your terminal/)).toBeNull();
    const done = screen.getByRole("listitem", { name: "GitHub or GitLab issues" });
    expect(within(done).getByText("Connected")).toBeInTheDocument();
    expect(within(done).queryByRole("button")).toBeNull();
  });

  it("copies an agent prompt that installs, hands the secret back and verifies", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    render(<PluginsPanel data={catalog} guideHref="/guide" />);
    fireEvent.click(
      screen.getByRole("button", { name: "Copy prompt to connect Sentry" }),
    );
    await waitFor(() => expect(writeText).toHaveBeenCalled());
    const prompt = writeText.mock.calls[0]![0] as string;
    expect(prompt).toContain("Connect Sentry to repowise");
    expect(prompt).toContain("because repowise found sentry-sdk in requirements.txt");
    expect(prompt).toContain("`repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN`");
    // A secret step is handed to the person, never run by the agent.
    expect(prompt).toContain("do not run it yourself");
    expect(prompt).toContain("never ask me for the value");
    expect(prompt).toContain("`repowise sources sync --source sentry`");
  });

  it("has an install prompt follow the steps the install prints", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    render(<PluginsPanel data={{ ...catalog, available: [linear] }} guideHref="/guide" />);
    fireEvent.click(
      screen.getByRole("button", { name: "Copy prompt to connect Linear" }),
    );
    await waitFor(() => expect(writeText).toHaveBeenCalled());
    const prompt = writeText.mock.calls[0]![0] as string;
    expect(prompt).toContain("run `repowise plugins add linear` and follow the steps it prints");
    expect(prompt).toContain("Installing a package waits for my yes");
    expect(prompt).not.toContain("because repowise found");
  });

  it("offers no agent step where the source has nothing to read", () => {
    const none = {
      ...forge,
      state: "not_applicable",
      next_command: "git remote add origin <url>",
    };
    render(<PluginsPanel data={{ ...catalog, available: [none] }} guideHref="/guide" />);
    const card = screen.getByRole("listitem", { name: "GitHub or GitLab issues" });
    expect(within(card).getByText("Nothing to read here")).toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: /Copy prompt/ })).toBeNull();
    showCommands(card);
    expect(within(card).getByText("git remote add origin <url>")).toBeInTheDocument();
    expect(within(card).queryByText(/plugins add/)).toBeNull();
  });

  it("puts the host's extra line under the catalog, never above them", () => {
    render(<PluginsPanel data={catalog} guideHref="/guide" catalogExtra={<p>hosted tip</p>} />);
    const tip = screen.getByText("hosted tip");
    const connected = screen.getByRole("region", { name: "Connected" });
    const sources = screen.getByRole("region", { name: "Sources" });
    expect(connected.compareDocumentPosition(tip) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(tip.compareDocumentPosition(sources) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("titles the only group plainly when nothing is suggested", () => {
    render(<PluginsPanel data={{ ...catalog, available: [linear] }} guideHref="/guide" />);
    expect(screen.getByRole("region", { name: "Plugins you can connect" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Suggested for this repository" })).toBeNull();
  });
});
