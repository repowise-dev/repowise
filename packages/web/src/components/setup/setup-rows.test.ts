import { describe, expect, it } from "vitest";
import type { ActionRule } from "@repowise-dev/types/actions";
import {
  agentListRows,
  allRows,
  deriveSetup,
  ladderFacts,
  ladderProgress,
  type DeriveOptions,
  type RungKey,
  type SetupRow,
  type SetupView,
} from "./setup-rows";
import { doneFixture, NOW, setupFixture, stepFixture, stepsFixture } from "./setup-fixture";

const OPTS: DeriveOptions = { repoName: "orbit-api", now: NOW, relative: (iso) => `@${iso}` };
const ids = (rows: SetupRow[]) => rows.map((r) => r.id);
const rung = (view: SetupView, key: RungKey) => view.rungs.find((g) => g.key === key)!.rows;
/** Rungs 1 and 2: the map and the agent, where their problems stay. */
const top = (view: SetupView) => [...rung(view, "map"), ...rung(view, "agent")];

describe("deriveSetup", () => {
  it("lays rows out by rung, in the ladder's order, with maintenance apart", () => {
    const view = deriveSetup(setupFixture(), OPTS);
    expect(view.rungs.map((g) => g.key)).toEqual(["map", "agent", "answers", "coverage", "running_system", "depth"]);
    expect(view.rungs.map((g) => ids(g.rows))).toEqual([
      ["index", "sync"],
      ["agent"],
      ["model"],
      ["coverage"],
      ["evidence"],
      ["rewrite"],
    ]);
    expect(view.maintenance).toEqual([]);
    expect(view.depth).toEqual([]);
    // No setup block served: no count, rather than a guessed one.
    expect(view.progress).toBeNull();
    expect(view.allDone).toBe(false);
  });

  it("offers to connect an installed agent while a registered one waits for its first call", () => {
    const agent = rung(deriveSetup(setupFixture(), OPTS), "agent")[0]!;
    expect(agent.tone).toBe("waiting");
    expect(agent.detail).toEqual({
      key: "agent.detailWaitingOther",
      values: { agents: "Claude Code", count: 1, other: "Cursor" },
    });
    expect(agent.action).toEqual({ kind: "connect", agentId: "cursor", agentName: "Cursor" });
    expect(agent.command).toBe("repowise agents add --target=cursor");
    // Cursor loads every schema up front, so it is listed the core tools.
    expect(agent.note).toEqual({ key: "agent.coreTools", values: { agents: "Cursor", count: 1 } });
  });

  it("adds no core-tools note when every agent it names is listed the standard tools", () => {
    const base = setupFixture();
    const onlyClaude = setupFixture({ agents: (base.agents ?? []).filter((a) => a.id === "claude-code") });
    expect(rung(deriveSetup(onlyClaude, OPTS), "agent")[0]!.note).toBeUndefined();
  });

  it("says agent answers are ranked evidence while no model is set up", () => {
    const keyless = setupFixture({ model: { docs_mode: "deterministic", active_provider: null, configured_providers: [] } });
    const model = rung(deriveSetup(keyless, OPTS), "answers")[0]!;
    expect(model.detail).toEqual({ key: "model.detailNone" });
    expect(model.prompt.state).toContain("get_answer returns ranked evidence");
    const keyed = setupFixture({ model: { docs_mode: "deterministic", active_provider: "anthropic", configured_providers: ["anthropic"] } });
    expect(rung(deriveSetup(keyed, OPTS), "answers")[0]!.prompt.state).not.toContain("ranked evidence");
  });

  it("is done when every rung the server serves is done and an agent has called", () => {
    const view = deriveSetup(doneFixture({ setup: stepsFixture([], { rungs_done: [1, 2, 3, 4, 5, 6, 7] }) }), OPTS);
    expect(view.progress).toEqual({ done: 5, total: 5 });
    expect(view.allDone).toBe(true);
    expect(top(view).every((r) => r.tone === "done")).toBe(true);
    expect(rung(view, "agent")[0]!.detail).toEqual({
      key: "agent.detailCalled",
      values: { agent: "Claude Code", when: "@2026-10-25T11:56:00Z" },
    });
  });

  it("moves an index with skipped files into Needs attention, with the files", () => {
    const s = setupFixture();
    const view = deriveSetup(
      { ...s, index: { ...s.index, parse_error_count: 2, parse_error_files: ["a.py", "b.py"] } },
      OPTS,
    );
    // A problem stays on its own rung, marked, rather than moving above the ladder.
    expect(ids(rung(view, "map"))).toEqual(["index-parse", "sync"]);
    const row = rung(view, "map")[0]!;
    expect(row.action).toEqual({ kind: "prompt" });
    expect(row.files).toEqual(["a.py", "b.py"]);
    expect(row.prompt).toMatchObject({ fix: true, verify: "doctor", items: ["a.py", "b.py"] });
    // The doctor command shows the files; it is not a fix, so the prompt names none.
    expect(row.prompt.command).toBeUndefined();
    expect(row.tone).toBe("attention");
  });

  it("keeps the Not indexed row when an incomplete index also skipped files", () => {
    const s = setupFixture();
    const view = deriveSetup(
      { ...s, index: { ...s.index, state: "incomplete", parse_error_count: 1, parse_error_files: ["a.py"] } },
      OPTS,
    );
    expect(ids(rung(view, "map"))).toEqual(["index-parse", "index", "sync"]);
    expect(rung(view, "map")[1]!.status).toEqual({ key: "index.statusIncomplete" });
  });

  it("flags an index that is behind HEAD", () => {
    const s = setupFixture();
    const view = deriveSetup({ ...s, index: { ...s.index, state: "behind", live_head: "9999999aaa" } }, OPTS);
    expect(ids(rung(view, "map"))).toEqual(["index-behind", "sync"]);
    expect(rung(view, "map")[0]!.command).toBe("repowise update");
  });

  it("says the update rebuilds when the indexed commit is no longer in the history", () => {
    const s = setupFixture();
    const index = { ...s.index, state: "behind" as const, live_head: "9999999aaa", indexed_commit_missing: true };
    const row = rung(deriveSetup({ ...s, index }, OPTS), "map")[0]!;
    expect(row.id).toBe("index-behind");
    expect(row.command).toBe("repowise update");
    expect(row.detail).toEqual({ key: "index.detailMissing", values: { indexed: "abcdef1" } });
    expect(row.prompt!.command).toBe("repowise update");
    expect(row.prompt!.state).toContain("abcdef1, which is no longer in this repository's history");
  });

  it("shows an index behind HEAD once when doctor reports it too", () => {
    const s = setupFixture();
    const view = deriveSetup(
      {
        ...s,
        index: { ...s.index, state: "behind", live_head: "9999999aaa" },
        checks: [
          {
            id: "index-freshness",
            name: "Index freshness",
            level: "warn",
            detail: "indexed at 1234567a; HEAD has moved on to 9999999a",
            fix: "repowise update",
          },
          {
            id: "update-lock",
            name: "Update lock",
            level: "warn",
            detail: "An update (pid 42) has held the lock for 9.0h.",
          },
        ],
      },
      OPTS,
    );
    expect(ids(rung(view, "map"))).toEqual(["index-behind", "sync"]);
    expect(ids(view.maintenance)).toEqual(["check-update-lock"]);
  });

  it("names the wrong-folder case for an agent with no call a day after it connected", () => {
    const s = setupFixture();
    const old = { ...s, index: { ...s.index, indexed_at: "2026-10-23T12:00:00Z" } };
    const view = deriveSetup(old, OPTS);
    expect(ids(rung(view, "agent"))).toEqual(["agent-silent-claude-code"]);
    expect(rung(view, "agent")[0]!.detail).toEqual({
      key: "agent.detailNoCalls",
      values: { agent: "Claude Code", repo: "orbit-api" },
    });

    // Seen connected in this browser an hour ago: not a day yet.
    const recent = deriveSetup(old, {
      ...OPTS,
      agentSeenAt: { "claude-code": "2026-10-25T11:00:00Z" },
    });
    expect(ids(rung(recent, "agent"))).toEqual(["agent"]);
  });

  it("turns doctor warnings and failures into index maintenance rows, except the sync hook row", () => {
    const view = deriveSetup(
      setupFixture({
        checks: [
          { id: "post-commit-hook", name: "Post-commit hook", level: "warn", detail: "not installed" },
          { id: "vector-store", name: "Vector store", level: "fail", detail: "missing", fix: "repowise reindex" },
        ],
      }),
      OPTS,
    );
    expect(ids(view.maintenance)).toEqual(["check-vector-store"]);
    expect(view.maintenance[0]).toMatchObject({
      title: { text: "Vector store" },
      status: { key: "check.statusFail" },
      command: "repowise reindex",
    });
  });

  it("drops a closing (run X) from doctor text when it repeats the row command", () => {
    const view = deriveSetup(
      setupFixture({
        checks: [
          { id: "vector-store", name: "Vector store", level: "fail", detail: "missing (run: repowise reindex)", fix: "repowise reindex" },
          { id: "config", name: "Config", level: "warn", detail: "stale (run repowise doctor --fix)", fix: "repowise init" },
        ],
      }),
      OPTS,
    );
    expect(view.maintenance[0]!.detail).toEqual({ text: "missing" });
    expect(view.maintenance[0]!.prompt).toMatchObject({
      state: "missing",
      command: "repowise reindex",
      fromDoctor: true,
      fix: true,
    });
    // A different command in the hint is information, so it stays.
    expect(view.maintenance[1]!.detail).toEqual({ text: "stale (run repowise doctor --fix)" });
  });

  it("gives a doctor check with no fix a prompt with no command", () => {
    const view = deriveSetup(
      setupFixture({ checks: [{ id: "database", name: "Database", level: "fail", detail: "locked" }] }),
      OPTS,
    );
    const row = view.maintenance[0]!;
    expect(row.command).toBe("repowise doctor --format json");
    expect(row.prompt.command).toBeUndefined();
  });

  it("shows a hook whose script is missing with its command, and PATH advice in the prompt", () => {
    const detail =
      "not found, so those hooks do nothing: repowise-augment (~/.claude/settings.json, the repowise Claude Code plugin). Add C:/env/Scripts to PATH.";
    const view = deriveSetup(
      setupFixture({
        checks: [
          { id: "agent-hook-scripts", name: "Agent hook scripts", level: "warn", detail, fix: "repowise agents refresh" },
        ],
      }),
      OPTS,
    );
    expect(view.maintenance[0]).toMatchObject({
      id: "check-agent-hook-scripts",
      status: { key: "check.statusWarn" },
      title: { text: "Agent hook scripts" },
      detail: { text: detail },
      command: "repowise agents refresh",
      prompt: { command: "repowise agents refresh", state: detail, fromDoctor: true, fix: true },
    });
  });

  it("offers a discovered coverage report and the model sheet", () => {
    const view = deriveSetup(setupFixture(), OPTS);
    const [model, coverage, rewrite] = [rung(view, "answers")[0], rung(view, "coverage")[0], rung(view, "depth")[0]];
    expect(model!.action).toEqual({ kind: "model", hasModel: false });
    expect(coverage!.tone).toBe("found");
    expect(coverage!.action).toEqual({ kind: "coverage", path: "coverage/lcov.info" });
    expect(coverage!.command).toBe("repowise coverage add coverage/lcov.info");
    expect(rewrite!.action).toEqual({ kind: "hook", hook: "rewrite", enabled: false, unavailable: false });
  });

  it("points at coverage setup, not a placeholder, when no report is on disk", () => {
    const s = setupFixture();
    const none = rung(deriveSetup({ ...s, coverage: { ...s.coverage, discovered: [] } }, OPTS), "coverage")[0]!;
    expect(none.tone).toBe("off");
    expect(none.command).toBe("repowise coverage setup");
    expect(none.prompt?.command).toBe("repowise coverage setup");
  });
});

describe("sections the server could not read", () => {
  const unreadable = (command: string) => ({ key: "unreadable.detail", values: { command } });
  const OLD_INDEX = { indexed_at: "2026-10-20T12:00:00Z" };

  it("calls_available false: no silent-agent row, and a registered agent is not failing", () => {
    const s = setupFixture({ calls_available: false });
    const view = deriveSetup({ ...s, index: { ...s.index, ...OLD_INDEX } }, OPTS);
    const agent = rung(view, "agent")[0]!;
    expect(agent.id).toBe("agent");
    expect(agent.tone).toBe("done");
    expect(agent.detail).toEqual(unreadable("repowise status"));
  });

  it("agents_available false: the agent row says it couldn't read, not that none is connected", () => {
    const agent = rung(deriveSetup(setupFixture({ agents_available: false, agents: [] }), OPTS), "agent")[0]!;
    expect(agent.status).toEqual({ key: "unreadable.status" });
    expect(agent.detail).toEqual(unreadable("repowise agents"));
    expect(agent.action).toBeNull();
  });

  it("model_available false: the model row is not 'built from index'", () => {
    const model = rung(deriveSetup(setupFixture({ model_available: false }), OPTS), "answers")[0]!;
    expect(model.status).toEqual({ key: "unreadable.status" });
    expect(model.detail).toEqual(unreadable("repowise status"));
    const llm = setupFixture({ model_available: false });
    const written = rung(deriveSetup({ ...llm, model: { ...llm.model, docs_mode: "llm" } }, OPTS), "answers")[0]!;
    expect(written.status).toEqual({ key: "model.statusLlm" });
  });

  it("coverage_available false: no 'not found' state and no report action", () => {
    const coverage = rung(deriveSetup(setupFixture({ coverage_available: false }), OPTS), "coverage")[0]!;
    expect(coverage.status).toEqual({ key: "unreadable.status" });
    expect(coverage.detail).toEqual(unreadable("repowise coverage status"));
    expect(coverage.action).toBeNull();
  });

  it("checks_available false: flags the empty maintenance list as unknown", () => {
    expect(deriveSetup(setupFixture({ checks_available: false, checks: [] }), OPTS).checksUnreadable).toBe(true);
    expect(deriveSetup(setupFixture(), OPTS).checksUnreadable).toBe(false);
  });

  it("settings agent rows follow the same flags", () => {
    expect(agentListRows(setupFixture({ agents_available: false, agents: [] }), OPTS).map((r) => r.id)).toEqual([
      "agents-unreadable",
    ]);
    const rows = agentListRows(setupFixture({ calls_available: false }), OPTS);
    expect(rows[0]!.detail).toEqual(unreadable("repowise status"));
  });
});

describe("agentListRows", () => {
  it("lists connected, then installed, then the agents not installed in one row", () => {
    const rows = agentListRows(setupFixture(), OPTS);
    expect(ids(rows)).toEqual(["agent-claude-code", "agent-cursor", "agents-absent"]);
    expect(rows[0]!.action).toMatchObject({ kind: "disconnect", agentId: "claude-code" });
    expect(rows[1]!.detail).toEqual({
      key: "agents.detailInstalledWrites",
      values: { path: ".cursor/mcp.json" },
    });
    expect(rows[2]!.title).toEqual({ text: "Codex" });
  });
});

describe("setup steps on the rows", () => {
  const withSteps = (rules: Parameters<typeof stepFixture>[], extra = {}) =>
    setupFixture({ setup: stepsFixture(rules.map((args) => stepFixture(...args))), ...extra });
  const row = (view: SetupView, id: string) => allRows(view).find((r) => r.id === id)!;

  it("anchors each row by the rule that raises it", () => {
    const view = deriveSetup(setupFixture(), OPTS);
    expect(row(view, "sync").anchors).toEqual(["sync_hook_missing"]);
    expect(row(view, "coverage").anchors).toEqual(["coverage_found", "coverage_missing", "coverage_stale"]);
    expect(row(view, "model").anchors).toEqual(["docs_model_ready", "provider_missing", "provider_unkeyed", "provider_none"]);
    expect(row(view, "evidence").anchors).toEqual(["evidence_found", "runtime_missing", "runtime_stale", "plugin_suggested"]);
    expect(row(view, "rewrite").anchors).toEqual(["distill_suggested"]);
  });

  it("names the key or local model found here on the model row", () => {
    const view = deriveSetup(
      withSteps([["docs_model_ready", { why: [{ label: "model found", value: "Uses your Anthropic key", basis: "measured" }] }]]),
      OPTS,
    );
    // One line: the source replaces "<providers> ready on this machine", never a second line.
    expect(row(view, "model").detail).toEqual({ key: "model.ready", values: { source: "Uses your Anthropic key" } });
    expect(row(view, "model").note).toBeUndefined();
  });

  it("gives the model row the command its served step gives, as repowise next does", () => {
    const none = withSteps([["provider_none", { command: "repowise config set provider <provider>" }]], {
      model: { docs_mode: "deterministic", active_provider: null, configured_providers: [] },
    });
    const model = row(deriveSetup(none, OPTS), "model");
    expect(model.command).toBe("repowise config set provider <provider>");
    expect(model.prompt.command).toBe("repowise config set provider <provider>");
    expect(model.detail).toEqual({ key: "model.detailNone" });
    expect(row(deriveSetup(setupFixture(), OPTS), "model").command).toBe("repowise generate");
  });

  it("suggests distill once usage unlocks it, and leaves it quiet before", () => {
    expect(row(deriveSetup(setupFixture(), OPTS), "rewrite").tone).toBe("off");
    const unlocked = row(deriveSetup(withSteps([["distill_suggested"]]), OPTS), "rewrite");
    expect(unlocked.tone).toBe("found");
    expect(unlocked.status).toEqual({ key: "rewrite.statusSuggested" });
  });

  it("counts a suggested distill row among the rows usage unlocked", () => {
    const quiet = deriveSetup(setupFixture(), OPTS);
    expect(ids(rung(quiet, "depth"))).toEqual(["rewrite"]);
    expect(ids(quiet.depth)).not.toContain("rewrite");
    const suggested = deriveSetup(withSteps([["distill_suggested"]]), OPTS);
    expect(ids(suggested.depth)).toContain("rewrite");
  });

  it("reads the running system as found, on, or none", () => {
    const found = row(deriveSetup(withSteps([["evidence_found", { details: [{ path: "prof.pprof", line: null, symbol: null, marker: null, severity: null, reason: "pprof", ref: null }] }]]), OPTS), "evidence");
    expect(found.tone).toBe("found");
    expect(found.action).toEqual({ kind: "prompt" });
    expect(found.files).toEqual(["prof.pprof"]);
    expect(found.buildPrompt!()).toContain("repowise evidence setup --format json");
    expect(row(deriveSetup(setupFixture(), { ...OPTS, evidenceStatus: "measured" }), "evidence").tone).toBe("done");
    expect(row(deriveSetup(setupFixture(), OPTS), "evidence").tone).toBe("off");
    // Test runs alone keep the runtime_missing step open: the row is not done.
    const testsOnly = deriveSetup(withSteps([["runtime_missing", {}]]), { ...OPTS, evidenceStatus: "measured" });
    expect(row(testsOnly, "evidence").tone).toBe("off");
  });

  it("never reads stale evidence as on: another commit, or the runtime_stale step, needs attention", () => {
    const stale = row(deriveSetup(setupFixture(), { ...OPTS, evidenceStatus: "stale" }), "evidence");
    expect(stale.tone).toBe("attention");
    expect(stale.detail).toEqual({ key: "evidence.detailStale" });
    expect(stale.action).toEqual({ kind: "prompt" });
    // A run at this commit that ranks nothing is not "measured at another commit".
    for (const status of ["not_ranked", "ahead_of_index"]) {
      expect(row(deriveSetup(setupFixture(), { ...OPTS, evidenceStatus: status }), "evidence").tone).not.toBe("attention");
    }
    const impact = "The newest run was ingested 40 days before the latest commit.";
    const old = row(
      deriveSetup(withSteps([["runtime_stale", { impact, command: "repowise evidence setup" }]]), { ...OPTS, evidenceStatus: "measured" }),
      "evidence",
    );
    expect(old.tone).toBe("attention");
    expect(old.detail).toEqual({ text: impact });
  });

  it("marks stale coverage as needing a refresh, never on", () => {
    const s = setupFixture({ setup: stepsFixture([stepFixture("coverage_stale", { impact: "Measured 30 days ago." })]) });
    const stale = row(deriveSetup({ ...s, coverage: { ...s.coverage, ingested_at: "2026-09-01T00:00:00Z" } }, OPTS), "coverage");
    expect(stale.tone).toBe("attention");
    expect(stale.status).toEqual({ key: "coverage.statusStale" });
    expect(stale.detail).toEqual({ text: "Measured 30 days ago." });
  });

  it("gives each suggested plugin a row by its id, with the catalog's words, mark and every step", () => {
    const plugin = stepFixture("plugin_suggested", {
      plugin: "sentry",
      title: "Connect production errors from Sentry",
      impact: "Found sentry-sdk in requirements.txt. Connected, each production error names its function.",
      why: [{ label: "found", value: "sentry-sdk in requirements.txt", basis: "measured" }],
      command: "repowise plugins add sentry",
      commands: [
        { purpose: "Install", mcp: null, cli: "repowise plugins add sentry" },
        { purpose: "Only the person has it", mcp: null, cli: "repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN" },
        { purpose: "First sync", mcp: null, cli: "repowise sources sync --source sentry" },
      ],
    });
    const s = setupFixture({
      setup: stepsFixture([plugin], {
        plugins: { sentry: { title: "Sentry", unlocks: "Each production error names the function it was raised in.", mark: "sentry", docs: "https://docs" } },
      }),
    });
    const view = deriveSetup(s, OPTS);
    expect(ids(rung(view, "running_system"))).toEqual(["evidence", "plugin-sentry"]);
    const r = row(view, "plugin-sentry");
    expect(r).toMatchObject({
      tone: "found",
      title: { text: "Sentry" },
      detail: { text: "Each production error names the function it was raised in." },
      note: { key: "plugin.found", values: { found: "sentry-sdk in requirements.txt" } },
      mark: "sentry",
      command: "repowise plugins add sentry",
      action: { kind: "prompt" },
      // Every step in the order it is taken, each marked by who takes it.
      steps: [
        { kind: "run", command: "repowise plugins add sentry" },
        { kind: "secret", key: "REPOWISE_PLUGIN_SENTRY_TOKEN", command: "repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN" },
        { kind: "run", command: "repowise sources sync --source sentry" },
      ],
    });
    // The secret is the person's: the agent's steps leave it out and wait for it.
    expect(r.prompt.items).toEqual(["repowise plugins add sentry", "repowise sources sync --source sentry"]);
    expect(r.prompt.state).toContain("I set REPOWISE_PLUGIN_SENTRY_TOKEN myself");
  });

  it("never hands the agent the secret as its first step", () => {
    const step = stepFixture("plugin_suggested", {
      plugin: "postgres",
      command: "repowise config set-secret REPOWISE_PLUGIN_POSTGRES_URL",
      commands: [
        { purpose: "Secret", mcp: null, cli: "repowise config set-secret REPOWISE_PLUGIN_POSTGRES_URL" },
        { purpose: "First sync", mcp: null, cli: "repowise sources sync --source postgres" },
      ],
    });
    const r = row(deriveSetup(setupFixture({ setup: stepsFixture([step]) }), OPTS), "plugin-postgres");
    expect(r.command).toBe("repowise sources sync --source postgres");
    expect(r.prompt.command).toBe("repowise sources sync --source postgres");
    // The row still shows the secret before the sync it needs.
    expect(r.steps?.map((s) => s.kind)).toEqual(["secret", "run"]);
  });

  it("marks a setting with a placeholder as the person's to fill, keeping core's order", () => {
    const step = stepFixture("plugin_suggested", {
      plugin: "sentry",
      command: "repowise config set plugins.sentry.org '<value>'",
      commands: [
        { purpose: "Org", mcp: null, cli: "repowise config set plugins.sentry.org '<value>'" },
        { purpose: "Projects", mcp: null, cli: "repowise config set plugins.sentry.projects '<value>'" },
        { purpose: "Secret", mcp: null, cli: "repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN" },
        { purpose: "First sync", mcp: null, cli: "repowise sources sync --source sentry" },
      ],
    });
    const r = row(deriveSetup(setupFixture({ setup: stepsFixture([step]) }), OPTS), "plugin-sentry");
    expect(r.steps?.map((s) => s.kind)).toEqual(["fill", "fill", "secret", "run"]);
    // A payload with only the lead command still keeps its placeholder behind the toggle.
    const bare = { ...step, commands: [] };
    const lone = row(deriveSetup(setupFixture({ setup: stepsFixture([bare]) }), OPTS), "plugin-sentry");
    expect(lone.steps).toEqual([{ kind: "fill", command: "repowise config set plugins.sentry.org '<value>'" }]);
  });

  it("falls back to core's words for a plugin the payload carries no catalog entry for", () => {
    const step = stepFixture("plugin_suggested", { plugin: "postgres", title: "Connect `Postgres`", impact: "It times queries." });
    const r = row(deriveSetup(setupFixture({ setup: stepsFixture([step]) }), OPTS), "plugin-postgres");
    expect(r.title).toEqual({ text: "Connect Postgres" });
    expect(r.detail).toEqual({ text: "It times queries." });
    const short = stepFixture("plugin_suggested", { plugin: "postgres", impact: "It times queries.", payoff: "Database time per function." });
    expect(row(deriveSetup(setupFixture({ setup: stepsFixture([short]) }), OPTS), "plugin-postgres").detail).toEqual({
      text: "Database time per function.",
    });
    expect(r.mark).toBeUndefined();
  });

  it("builds depth rows from the unlocked steps, in a fixed order, with core's words", () => {
    const view = deriveSetup(
      withSteps([
        ["settings_suggested", { title: "Review 3 settings that fit this repository", command: "repowise config list --suggested" }],
        ["always_load_suggested", { title: "Load the four read tools up front", impact: "About 2.5k tokens a turn.", command: "repowise config set mcp.always_load true" }],
      ]),
      OPTS,
    );
    expect(ids(view.depth)).toEqual(["always-load", "settings"]);
    expect(view.depth[0]!.title).toEqual({ text: "Load the four read tools up front" });
    expect(view.depth[0]!.anchors).toEqual(["always_load_suggested"]);
    expect(view.depth[0]!.prompt.command).toBe("repowise config set mcp.always_load true");
  });
});

describe("ladder count", () => {
  const steps = (rules: string[], over = {}) => stepsFixture(rules.map((r) => stepFixture(r)), over);

  it("counts rungs done of the ladder's, with the map needing a current index and the agent a call", () => {
    const facts = ladderFacts(doneFixture({ setup: steps([], { rungs_done: [1, 2, 3, 4, 5, 6, 7] }) }))!;
    expect(ladderProgress(facts)).toEqual({ done: 5, total: 5 });
    // Core marks the agent rung done when no row asks; the web counts the first call.
    const waiting = ladderFacts(setupFixture({ setup: steps([], { rungs_done: [1, 2, 3, 4, 5] }) }))!;
    expect(ladderProgress(waiting)).toEqual({ done: 4, total: 5 });
    const s = doneFixture({ setup: steps([], { rungs_done: [1, 2, 3, 4, 5] }) });
    expect(ladderProgress(ladderFacts({ ...s, index: { ...s.index, state: "behind" } })!)).toEqual({ done: 4, total: 5 });
  });

  it("reopens a done rung while a step on it is open", () => {
    const facts = ladderFacts(doneFixture({ setup: steps(["coverage_found"], { rungs_done: [1, 2, 3, 4, 5], rungs_open: [4] }) }))!;
    expect(ladderProgress(facts)).toEqual({ done: 4, total: 5 });
  });

  it("reads the agent from the served agent fact first", () => {
    const configured = ladderFacts(doneFixture({ setup: steps([], { agent: { state: "configured", configured: ["claude-code"] } }) }))!;
    expect(configured.agentCalled).toBe(false);
    const called = ladderFacts(setupFixture({ setup: steps([], { agent: { state: "called", first_call_at: "2026-10-25T11:00:00Z" } }) }))!;
    expect(called.agentCalled).toBe(true);
  });

  it("keeps the onboarding step's rung open while core leads with it", () => {
    const docs = { stage: "build_docs" as const, rung: 3, title: "Build the docs", impact: "", command: "repowise update --full" };
    const facts = ladderFacts(doneFixture({ setup: steps([], { rungs_done: [1, 2, 3, 4, 5], onboarding_step: docs }) }))!;
    expect(ladderProgress(facts)).toEqual({ done: 4, total: 5 });
  });

  it("has no count while the steps could not be read", () => {
    expect(ladderFacts(doneFixture())).toBeNull();
  });
});

describe("anchors", () => {
  /** Every rule, flagged when it is a setup step; a rule added to the union must be placed here. */
  const RULES: Record<ActionRule, boolean> = {
    live_secret: false,
    fresh_regressions: false,
    fragile_file: false,
    fix_concentration: false,
    fix_first: false,
    stale_decision: false,
    knowledge_loss: false,
    broken_doc_refs: false,
    dead_code_batch: false,
    sync_hook_missing: true,
    coverage_found: true,
    evidence_found: true,
    plugin_suggested: true,
    sources_unsynced: true,
    decisions_unchecked: true,
    docs_model_ready: true,
    provider_missing: true,
    provider_unkeyed: true,
    provider_none: true,
    settings_suggested: true,
    always_load_suggested: true,
    distill_suggested: true,
    coverage_missing: true,
    coverage_stale: true,
    runtime_missing: true,
    runtime_stale: true,
  };

  it("gives every setup rule a row its #rule link lands on", () => {
    const setupRules = (Object.keys(RULES) as ActionRule[]).filter((r) => RULES[r]);
    const view = deriveSetup(setupFixture({ setup: stepsFixture(setupRules.map((r) => stepFixture(r, { plugin: r === "plugin_suggested" ? "sentry" : null }))) }), OPTS);
    const anchored = new Set(allRows(view).flatMap((r) => r.anchors ?? []));
    expect(setupRules.filter((r) => !anchored.has(r))).toEqual([]);
    // A plugin's own link lands on its row.
    expect(ids(allRows(view))).toContain("plugin-sentry");
  });
});
