// @vitest-environment jsdom

import React from "react";
import { SWRConfig } from "swr";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { SetupResponse } from "@/lib/api/setup";
import { doneFixture, NOW, setupFixture, stepFixture, stepsFixture } from "./setup-fixture";

const mocks = vi.hoisted(() => ({
  getRepoSetup: vi.fn(),
  setSetupHook: vi.fn(),
  updateOnboardingState: vi.fn(),
  toastError: vi.fn(),
  toastSuccess: vi.fn(),
  setActionState: vi.fn(),
  evidenceStatus: "no_runtime_data",
}));

vi.mock("@/lib/api/setup", () => ({
  getRepoSetup: mocks.getRepoSetup,
  setSetupHook: mocks.setSetupHook,
  updateOnboardingState: mocks.updateOnboardingState,
  connectSetupAgent: vi.fn(),
  disconnectSetupAgent: vi.fn(),
  addSetupCoverage: vi.fn(),
  getOnboardingState: vi.fn(),
}));
vi.mock("@/lib/api/actions", () => ({ setActionState: mocks.setActionState }));
vi.mock("@/lib/api/runtime-evidence", () => ({
  getEvidenceStatus: async () => ({ status: mocks.evidenceStatus }),
}));
vi.mock("sonner", () => ({ toast: { error: mocks.toastError, success: mocks.toastSuccess } }));
// The sheet pulls in the providers and bulk generate flows; Setup only opens it.
vi.mock("@/components/model-upgrade/model-upgrade", () => ({
  useModelUpgrade: () => ({ openSheet: vi.fn(), sheet: null }),
}));

import { SetupPage } from "./setup-page";
import { hostedCardVisible } from "./hosted-setup-card";

const showCommand = (row: HTMLElement) =>
  fireEvent.click(within(row).getByRole("button", { name: "Show command" }));

function renderPage(setup: SetupResponse) {
  mocks.getRepoSetup.mockResolvedValue(setup);
  return render(
    <SWRConfig value={{ provider: () => new Map() }}>
      <SetupPage repoId="r1" repoName="orbit-api" />
    </SWRConfig>,
  );
}

beforeEach(() => {
  window.localStorage.clear();
  // Rows are derived against the wall clock; pin it to the fixture's moment.
  // Only Date is faked, so SWR and findBy* timers still run.
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.useRealTimers();
  window.location.hash = "";
  mocks.evidenceStatus = "no_runtime_data";
});

describe("SetupPage", () => {
  it("counts the served ladder, lays rows out by rung and links the tour", async () => {
    renderPage(setupFixture({ setup: stepsFixture([], { rungs_done: [1, 3, 4, 5] }) }));
    expect(await screen.findByText(/4 of 5 setup steps done/)).toBeTruthy();
    const headings = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
    expect(headings).toEqual([
      "Map the code",
      "Connect your agent",
      "Written answers",
      "Test coverage",
      "Connect the running system",
      "Tune",
    ]);
    expect(screen.getByRole("link", { name: "Take the tour" }).getAttribute("href")).toBe(
      "/repos/r1/overview?tour=1",
    );
  });

  it("links each row to the settings page that holds its control, once", async () => {
    renderPage(setupFixture());
    expect(await screen.findByText("Map the code")).toBeTruthy();
    // The switches and buttons live on the settings pages, not here too.
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.queryByRole("button", { name: "Connect Cursor" })).toBeNull();
    const hrefs = screen
      .getAllByRole("link", { name: /^Change in / })
      .map((a) => a.getAttribute("href"));
    expect(hrefs).toContain("/repos/r1/settings/sync");
    expect(hrefs).toContain("/repos/r1/settings/agents");
  });

  it("gives a row that needs a look the copy action on its own rung, its status in words and no preview box", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    const s = setupFixture();
    renderPage({ ...s, index: { ...s.index, parse_error_count: 1, parse_error_files: ["gen.py"] } });
    expect(await screen.findByText("Map the code")).toBeTruthy();
    expect(screen.queryByText("Needs attention")).toBeNull();
    expect(screen.queryByText("Prompt preview")).toBeNull();
    const row = document.querySelector("[data-row='index-parse']") as HTMLElement;
    expect(row.className).not.toMatch(/warning-muted/);
    expect(within(row).getByText("1 file skipped").className).not.toContain("sr-only");

    const copy = screen.getByRole("button", { name: "Copy prompt: Files that could not be parsed" });
    fireEvent.click(copy);
    await waitFor(() => expect(writeText).toHaveBeenCalled());
    const prompt = writeText.mock.calls[0]![0] as string;
    expect(prompt).toContain("repowise reports for orbit-api: Files that could not be parsed.");
    expect(prompt).toContain("- `gen.py`");
    expect(prompt).not.toMatch(/to confirm|until I confirm/);
    expect(await screen.findByText("Copied", { selector: "[aria-live='polite']" })).toBeTruthy();
  });

  it("shows a failed check's whole detail and marks it, and leaves a warning in the group quiet", async () => {
    renderPage(
      setupFixture({
        checks: [
          { id: "vector-store", name: "Vector store", level: "fail", detail: "missing (run repowise reindex)", fix: "repowise reindex" },
          { id: "stale-pages", name: "Stale pages", level: "warn", detail: "12 stale", fix: null },
        ],
      }),
    );
    await screen.findByText("Vector store");
    const failed = document.querySelector("[data-row='check-vector-store']") as HTMLElement;
    // The "(run X)" hint repeats the row's command, so it is gone from the detail.
    expect(within(failed).getByText("missing")).toBeTruthy();
    expect(within(failed).getByText("Failed").className).not.toContain("sr-only");
    expect(within(failed).getByText("Failed").className).toContain("--color-error");
    const warned = document.querySelector("[data-row='check-stale-pages']") as HTMLElement;
    expect(within(warned).getByText("Warning").className).toContain("sr-only");
  });
});

describe("a check's text", () => {
  it("sets a command it names in code, without the backticks", async () => {
    renderPage(
      setupFixture({
        checks: [{ id: "stale-pages", name: "Stale pages", level: "fail", detail: "12 stale. `repowise update --full` rewrites them.", fix: null }],
      }),
    );
    await screen.findByText("Stale pages");
    const row = document.querySelector("[data-row='check-stale-pages']") as HTMLElement;
    expect(within(row).getByText("repowise update --full", { selector: "p code" })).toBeTruthy();
    expect(row.querySelector("p")!.textContent).not.toContain("`");
  });
});

describe("agent hook scripts row", () => {
  it("lists a hook that cannot find its script under Index maintenance with its fix", async () => {
    renderPage(
      setupFixture({
        checks: [
          {
            id: "agent-hook-scripts",
            name: "Agent hook scripts",
            level: "warn",
            detail: "not found, so those hooks do nothing: repowise-augment (repo/.codex/hooks.json). Add C:/env/Scripts to PATH.",
            fix: null,
          },
        ],
      }),
    );
    await screen.findByText("Agent hook scripts");
    const el = document.querySelector("[data-row='check-agent-hook-scripts']") as HTMLElement;
    const row = within(el);
    expect(row.getByText(/Add C:\/env\/Scripts to PATH\./)).toBeTruthy();
    // No single command fixes a PATH problem, so the row falls back to doctor.
    showCommand(el);
    expect(row.getByText("repowise doctor --format json")).toBeTruthy();
  });
});

describe("unreadable sections", () => {
  it("says doctor couldn't run instead of showing an empty Index maintenance", async () => {
    renderPage(setupFixture({ checks_available: false, checks: [] }));
    expect(await screen.findByText("Index maintenance")).toBeTruthy();
    expect(
      screen.getByText("Couldn't read this here. Run repowise doctor in a terminal to check."),
    ).toBeTruthy();
  });

  it("shows the unreadable line for coverage in place of its empty state", async () => {
    renderPage(setupFixture({ coverage_available: false }));
    expect(
      await screen.findByText("Couldn't read this here. Run repowise coverage status in a terminal to check."),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Use this report" })).toBeNull();
  });
});

describe("team line", () => {
  it("sits under the running system as one quiet line, and × hides it on this machine", async () => {
    mocks.updateOnboardingState.mockResolvedValue({ ...doneFixture().onboarding, hosted_card_hidden: true });
    renderPage(setupFixture());
    const line = await screen.findByRole("region", { name: "Team" });
    expect(within(line).getByRole("link", { name: "See what hosted adds" }).getAttribute("href")).toBe(
      "https://repowise.dev/hosted?src=local_web_setup_card",
    );
    // Never above the steps a person takes here: after rung 5, before tuning.
    const running = screen.getByRole("heading", { name: "Connect the running system" });
    const tune = screen.getByRole("heading", { name: "Tune" });
    expect(running.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(line.compareDocumentPosition(tune) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    fireEvent.click(within(line).getByRole("button", { name: "Hide on this machine" }));
    expect(screen.queryByRole("region", { name: "Team" })).toBeNull();
    expect(mocks.updateOnboardingState).toHaveBeenCalledWith({ hosted_card_hidden: true });
  });

  it("stays hidden with tips off, when signed in, or when hidden before", () => {
    const on = doneFixture().onboarding;
    expect(hostedCardVisible(on, false)).toBe(true);
    expect(hostedCardVisible({ ...on, hints_enabled: false }, false)).toBe(false);
    expect(hostedCardVisible({ ...on, signed_in: true }, false)).toBe(false);
    expect(hostedCardVisible({ ...on, hosted_card_hidden: true }, false)).toBe(false);
    expect(hostedCardVisible(on, true)).toBe(false);
  });
});

describe("finish setup hero", () => {
  const offered = () =>
    doneFixture({
      sync: { installed: false },
      setup: stepsFixture([stepFixture("sync_hook_missing")], {
        offer: "finish_setup",
        first_call_at: "2026-10-25T11:56:00Z",
        agent_calls: 3,
      }),
    });

  it("offers the pass once an agent has called, with one copy button and the CLI twin", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    renderPage(offered());
    const heading = await screen.findByRole("heading", { name: "Finish setup with your agent" });
    expect(within(heading.closest("section") as HTMLElement).getByText(/Claude Code made its first call/)).toBeTruthy();
    expect(screen.getByText("repowise next --prompt setup")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Copy prompt for your agent" }));
    await waitFor(() => expect(writeText).toHaveBeenCalled());
    expect(writeText.mock.calls[0]![0]).toContain("Finish setting up Repowise for this repository.");
  });

  it("is absent without the server's offer, even with steps left", async () => {
    renderPage(setupFixture({ setup: stepsFixture([stepFixture("sync_hook_missing")], { offer: null }) }));
    await screen.findByText(/setup steps done/);
    expect(screen.queryByText("Finish setup with your agent")).toBeNull();
  });

  it("Not now dismisses it for this repo", async () => {
    mocks.setActionState.mockResolvedValue({ action_id: "setup", state: "dismissed", until: null });
    renderPage(offered());
    fireEvent.click(await screen.findByRole("button", { name: "Not now" }));
    expect(screen.queryByText("Finish setup with your agent")).toBeNull();
    expect(mocks.setActionState).toHaveBeenCalledWith("r1", "setup", { state: "dismissed" });
  });
});

describe("rows a setup rule raises", () => {
  it("marks the row a #rule link names, and keeps #row-id links working", async () => {
    window.location.hash = "#sync_hook_missing";
    renderPage(setupFixture({ sync: { installed: false } }));
    await screen.findByText("Map the code");
    const sync = document.querySelector("[data-row='sync']") as HTMLElement;
    await waitFor(() => expect(sync.dataset.linked).toBe("true"));
    expect(document.getElementById("rewrite")?.getAttribute("data-row")).toBe("rewrite");
    expect(document.getElementById("docs_model_ready")?.closest("[data-row]")?.getAttribute("data-row")).toBe("model");
  });

  it("names the unsynced commits on the sync row", async () => {
    renderPage(
      setupFixture({
        sync: { installed: false },
        setup: stepsFixture([
          stepFixture("sync_hook_missing", { why: [{ label: "commits since last sync", value: "1,038", basis: "measured" }] }),
        ]),
      }),
    );
    expect(await screen.findByText("1,038 commits since the last sync.")).toBeTruthy();
  });

  it("shows performance evidence found on disk, with the connect-evidence prompt", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    renderPage(
      setupFixture({
        setup: stepsFixture([
          stepFixture("evidence_found", {
            surface: "performance",
            details: [{ path: ".benchmarks/run.json", line: null, symbol: null, marker: null, severity: null, reason: "pytest-benchmark", ref: null }],
          }),
        ]),
      }),
    );
    const el = (await screen.findByText("Running system")).closest("[data-row]") as HTMLElement;
    const row = within(el);
    showCommand(el);
    expect(row.getByText("repowise evidence setup")).toBeTruthy();
    fireEvent.click(row.getByRole("button", { name: /Copy prompt/ }));
    await waitFor(() => expect(writeText).toHaveBeenCalled());
    expect(writeText.mock.calls[0]![0]).toContain("repowise evidence setup --format json");
  });

  it("says the running system is on once runs rank something", async () => {
    mocks.evidenceStatus = "measured";
    renderPage(setupFixture({ setup: stepsFixture([]) }));
    const row = (await screen.findByText("Running system")).closest("[data-row]") as HTMLElement;
    await waitFor(() => expect(row.textContent).toContain("Production data is stored"));
  });

  it("reads runs measured at another commit as needing a refresh, never on", async () => {
    mocks.evidenceStatus = "stale";
    renderPage(setupFixture({ setup: stepsFixture([]) }));
    const row = (await screen.findByText("Running system")).closest("[data-row]") as HTMLElement;
    await waitFor(() => expect(row.textContent).toContain("measured at another commit"));
    expect(within(row).getByText("Needs a refresh")).toBeTruthy();
    expect(within(row).getByRole("button", { name: /^Copy prompt/ })).toBeTruthy();
  });

  it("shows a suggested plugin with its mark, payoff, prompt, command and the secret set in the terminal", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    renderPage(
      setupFixture({
        setup: stepsFixture(
          [
            stepFixture("plugin_suggested", {
              plugin: "sentry",
              title: "Connect production errors from Sentry",
              impact: "Found sentry-sdk in requirements.txt.",
              why: [{ label: "found", value: "sentry-sdk in requirements.txt", basis: "measured" }],
              command: "repowise plugins add sentry",
              commands: [
                { purpose: "Install", mcp: null, cli: "repowise plugins add sentry" },
                { purpose: "Secret", mcp: null, cli: "repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN" },
              ],
            }),
          ],
          { plugins: { sentry: { title: "Sentry", unlocks: "Each production error names its function.", mark: "sentry", docs: "https://docs" } } },
        ),
      }),
    );
    const el = (await screen.findByRole("img", { name: "Sentry" })).closest("[data-row]") as HTMLElement;
    const row = within(el);
    expect(row.queryByText("repowise plugins add sentry")).toBeNull();
    // The prompt leaves the secret to the person, so its note shows unopened.
    expect(row.getByText(/set in your terminal on purpose/)).toBeTruthy();
    showCommand(el);
    expect(row.getByText("Each production error names its function.")).toBeTruthy();
    expect(row.getByText("repowise plugins add sentry")).toBeTruthy();
    expect(row.getByText("repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN")).toBeTruthy();
    fireEvent.click(row.getByRole("button", { name: /^Copy prompt/ }));
    await waitFor(() => expect(writeText).toHaveBeenCalled());
    expect(writeText.mock.calls[0]![0]).toContain("I set REPOWISE_PLUGIN_SENTRY_TOKEN myself");
    expect(writeText.mock.calls[0]![0]).not.toContain("`repowise config set-secret");
    expect(document.getElementById("plugin-sentry")?.getAttribute("data-row")).toBe("plugin-sentry");
    expect(screen.getByRole("link", { name: "See every plugin" }).getAttribute("href")).toBe("/repos/r1/settings/plugins");
  });

  it("orders a plugin's steps install, settings, secret, sync, folded behind Show command", async () => {
    renderPage(
      setupFixture({
        setup: stepsFixture([
          stepFixture("plugin_suggested", {
            plugin: "sentry",
            title: "Connect production errors from Sentry",
            command: "repowise config set plugins.sentry.org '<value>'",
            commands: [
              { purpose: "Org", mcp: null, cli: "repowise config set plugins.sentry.org '<value>'" },
              { purpose: "Project", mcp: null, cli: "repowise config set plugins.sentry.project '<value>'" },
              { purpose: "Secret", mcp: null, cli: "repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN" },
              { purpose: "First sync", mcp: null, cli: "repowise sources sync --source sentry" },
            ],
          }),
        ]),
      }),
    );
    const el = (await screen.findByText("Connect production errors from Sentry")).closest("[data-row]") as HTMLElement;
    const row = within(el);
    expect(row.queryByText("repowise config set plugins.sentry.org '<value>'")).toBeNull();
    showCommand(el);
    const text = el.textContent!;
    expect(text.indexOf("plugins.sentry.org")).toBeLessThan(text.indexOf("set-secret"));
    expect(text.indexOf("set-secret")).toBeLessThan(text.indexOf("sources sync"));
    // Once over a run of settings.
    expect(row.getAllByText(/Replace <value> with your own/)).toHaveLength(1);
    expect(row.getByText("repowise config set plugins.sentry.org '<value>'")).toBeTruthy();
  });

  it("keeps the same hooks in dark across loading, a full ladder, a done one and a failed read", async () => {
    // The dogfood pass saw React error #310 (a hook count change) once in dark; React's dev build names it.
    document.documentElement.classList.add("dark");
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    const busy = setupFixture({
      setup: stepsFixture([
        stepFixture("plugin_suggested", {
          plugin: "postgres",
          commands: [
            { purpose: "Secret", mcp: null, cli: "repowise config set-secret REPOWISE_PLUGIN_POSTGRES_URL" },
            { purpose: "First sync", mcp: null, cli: "repowise sources sync --source postgres" },
          ],
        }),
        stepFixture("sources_unsynced", { title: "Sync the sentry source" }),
        stepFixture("always_load_suggested", { title: "Load the read tools up front" }),
      ]),
    });
    const payloads: Record<string, SetupResponse | Error> = {
      busy,
      done: doneFixture({ setup: stepsFixture([], { rungs_done: [1, 2, 3, 4, 5] }) }),
      failed: new Error("down"),
    };
    mocks.getRepoSetup.mockImplementation(async (id: string) => {
      const p = payloads[id]!;
      if (p instanceof Error) throw p;
      return p;
    });
    const page = (id: string) => (
      <SWRConfig value={{ provider: () => new Map(), shouldRetryOnError: false }}>
        <SetupPage repoId={id} repoName="orbit-api" />
      </SWRConfig>
    );
    const { rerender } = render(page("busy"));
    expect(await screen.findByText("Sync the sentry source")).toBeTruthy();
    rerender(page("done"));
    await waitFor(() => expect(screen.queryByText("Sync the sentry source")).toBeNull());
    rerender(page("failed"));
    rerender(page("busy"));
    expect(await screen.findByText("Sync the sentry source")).toBeTruthy();
    const hookErrors = errors.mock.calls.flat().map(String).filter((m) => /hooks|#310/i.test(m));
    expect(hookErrors).toEqual([]);
    document.documentElement.classList.remove("dark");
  });

  it("lists rows usage unlocked under Tune", async () => {
    renderPage(
      setupFixture({
        setup: stepsFixture([
          stepFixture("always_load_suggested", {
            title: "Load the four read tools up front",
            impact: "Costs about 2.5k tokens a turn.",
            command: "repowise config set mcp.always_load true",
          }),
        ]),
      }),
    );
    expect(await screen.findByText("Tune")).toBeTruthy();
    const row = document.getElementById("always_load_suggested")?.closest("[data-row]") as HTMLElement;
    expect(row.textContent).toContain("Load the four read tools up front");
    showCommand(row);
    expect(row.textContent).toContain("repowise config set mcp.always_load true");
  });
});
