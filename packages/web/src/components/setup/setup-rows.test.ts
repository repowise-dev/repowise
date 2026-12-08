import { describe, expect, it } from "vitest";
import { agentListRows, deriveSetup, ladderPosition, type DeriveOptions, type SetupRow } from "./setup-rows";
import { doneFixture, NOW, setupFixture, stepFixture, stepsFixture } from "./setup-fixture";

const OPTS: DeriveOptions = { repoName: "orbit-api", now: NOW, relative: (iso) => `@${iso}` };
const ids = (rows: SetupRow[]) => rows.map((r) => r.id);

describe("deriveSetup", () => {
  it("splits rows into essentials and optional, with no attention when nothing is wrong", () => {
    const view = deriveSetup(setupFixture(), OPTS);
    expect(view.attention).toEqual([]);
    expect(ids(view.essentials)).toEqual(["index", "agent", "sync"]);
    expect(ids(view.optional)).toEqual(["model", "coverage", "evidence", "rewrite"]);
    expect(view.depth).toEqual([]);
    expect(view.doneCount).toBe(2);
    expect(view.allDone).toBe(false);
  });

  it("offers to connect an installed agent while a registered one waits for its first call", () => {
    const agent = deriveSetup(setupFixture(), OPTS).essentials[1]!;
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
    expect(deriveSetup(onlyClaude, OPTS).essentials[1]!.note).toBeUndefined();
  });

  it("says agent answers are ranked evidence while no model is set up", () => {
    const keyless = setupFixture({ model: { docs_mode: "deterministic", active_provider: null, configured_providers: [] } });
    const model = deriveSetup(keyless, OPTS).optional[0]!;
    expect(model.detail).toEqual({ key: "model.detailNone" });
    expect(model.prompt.state).toContain("get_answer returns ranked evidence");
    const keyed = setupFixture({ model: { docs_mode: "deterministic", active_provider: "anthropic", configured_providers: ["anthropic"] } });
    expect(deriveSetup(keyed, OPTS).optional[0]!.prompt.state).not.toContain("ranked evidence");
  });

  it("is done when the index is current, an agent has called and sync is on", () => {
    const view = deriveSetup(doneFixture(), OPTS);
    expect(view.doneCount).toBe(3);
    expect(view.allDone).toBe(true);
    expect(view.essentials.every((r) => r.tone === "done")).toBe(true);
    expect(view.essentials[1]!.detail).toEqual({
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
    expect(ids(view.attention)).toEqual(["index-parse"]);
    expect(ids(view.essentials)).toEqual(["agent", "sync"]);
    const row = view.attention[0]!;
    expect(row.action).toEqual({ kind: "prompt" });
    expect(row.files).toEqual(["a.py", "b.py"]);
    expect(row.prompt).toMatchObject({ fix: true, verify: "doctor", items: ["a.py", "b.py"] });
    // The doctor command shows the files; it is not a fix, so the prompt names none.
    expect(row.prompt.command).toBeUndefined();
    // Skipped files do not undo a current index.
    expect(view.doneCount).toBe(2);
  });

  it("keeps the Not indexed row when an incomplete index also skipped files", () => {
    const s = setupFixture();
    const view = deriveSetup(
      { ...s, index: { ...s.index, state: "incomplete", parse_error_count: 1, parse_error_files: ["a.py"] } },
      OPTS,
    );
    expect(ids(view.attention)).toEqual(["index-parse"]);
    expect(view.essentials[0]!.status).toEqual({ key: "index.statusIncomplete" });
  });

  it("flags an index that is behind HEAD", () => {
    const s = setupFixture();
    const view = deriveSetup({ ...s, index: { ...s.index, state: "behind", live_head: "9999999aaa" } }, OPTS);
    expect(ids(view.attention)).toEqual(["index-behind"]);
    expect(view.attention[0]!.command).toBe("repowise update");
    expect(view.doneCount).toBe(1);
  });

  it("offers --since when the indexed commit is no longer in the history", () => {
    const s = setupFixture();
    const index = { ...s.index, state: "behind" as const, live_head: "9999999aaa", indexed_commit_missing: true };
    const row = deriveSetup({ ...s, index }, OPTS).attention[0]!;
    expect(row.id).toBe("index-behind");
    expect(row.command).toBe("repowise update --since <ref>");
    expect(row.detail).toEqual({ key: "index.detailMissing", values: { indexed: "abcdef1" } });
    expect(row.prompt!.command).toBe("repowise update --since <ref>");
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
    expect(ids(view.attention)).toEqual(["index-behind", "check-update-lock"]);
  });

  it("names the wrong-folder case for an agent with no call a day after it connected", () => {
    const s = setupFixture();
    const old = { ...s, index: { ...s.index, indexed_at: "2026-10-23T12:00:00Z" } };
    const view = deriveSetup(old, OPTS);
    expect(ids(view.attention)).toEqual(["agent-silent-claude-code"]);
    expect(view.attention[0]!.detail).toEqual({
      key: "agent.detailNoCalls",
      values: { agent: "Claude Code", repo: "orbit-api" },
    });
    expect(ids(view.essentials)).toEqual(["index", "sync"]);

    // Seen connected in this browser an hour ago: not a day yet.
    const recent = deriveSetup(old, {
      ...OPTS,
      agentSeenAt: { "claude-code": "2026-10-25T11:00:00Z" },
    });
    expect(recent.attention).toEqual([]);
  });

  it("turns doctor warnings and failures into attention rows, except the sync hook row", () => {
    const view = deriveSetup(
      setupFixture({
        checks: [
          { id: "post-commit-hook", name: "Post-commit hook", level: "warn", detail: "not installed" },
          { id: "vector-store", name: "Vector store", level: "fail", detail: "missing", fix: "repowise reindex" },
        ],
      }),
      OPTS,
    );
    expect(ids(view.attention)).toEqual(["check-vector-store"]);
    expect(view.attention[0]).toMatchObject({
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
    expect(view.attention[0]!.detail).toEqual({ text: "missing" });
    expect(view.attention[0]!.prompt).toMatchObject({
      state: "missing",
      command: "repowise reindex",
      fromDoctor: true,
      fix: true,
    });
    // A different command in the hint is information, so it stays.
    expect(view.attention[1]!.detail).toEqual({ text: "stale (run repowise doctor --fix)" });
  });

  it("gives a doctor check with no fix a prompt with no command", () => {
    const view = deriveSetup(
      setupFixture({ checks: [{ id: "database", name: "Database", level: "fail", detail: "locked" }] }),
      OPTS,
    );
    const row = view.attention[0]!;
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
    expect(view.attention[0]).toMatchObject({
      id: "check-agent-hook-scripts",
      status: { key: "check.statusWarn" },
      title: { text: "Agent hook scripts" },
      detail: { text: detail },
      command: "repowise agents refresh",
      prompt: { command: "repowise agents refresh", state: detail, fromDoctor: true, fix: true },
    });
  });

  it("offers a discovered coverage report and the model sheet", () => {
    const [model, coverage, , rewrite] = deriveSetup(setupFixture(), OPTS).optional;
    expect(model!.action).toEqual({ kind: "model", hasModel: false });
    expect(coverage!.tone).toBe("found");
    expect(coverage!.action).toEqual({ kind: "coverage", path: "coverage/lcov.info" });
    expect(coverage!.command).toBe("repowise coverage add coverage/lcov.info");
    expect(rewrite!.action).toEqual({ kind: "hook", hook: "rewrite", enabled: false, unavailable: false });
  });

  it("points at coverage setup, not a placeholder, when no report is on disk", () => {
    const s = setupFixture();
    const none = deriveSetup({ ...s, coverage: { ...s.coverage, discovered: [] } }, OPTS).optional[1]!;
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
    expect(view.attention).toEqual([]);
    const agent = view.essentials.find((r) => r.id === "agent")!;
    expect(agent.tone).toBe("done");
    expect(agent.detail).toEqual(unreadable("repowise status"));
    expect(view.doneCount).toBe(3);
  });

  it("agents_available false: the agent row says it couldn't read, not that none is connected", () => {
    const agent = deriveSetup(setupFixture({ agents_available: false, agents: [] }), OPTS).essentials[1]!;
    expect(agent.status).toEqual({ key: "unreadable.status" });
    expect(agent.detail).toEqual(unreadable("repowise agents"));
    expect(agent.action).toBeNull();
  });

  it("model_available false: the model row is not 'built from index'", () => {
    const model = deriveSetup(setupFixture({ model_available: false }), OPTS).optional[0]!;
    expect(model.status).toEqual({ key: "unreadable.status" });
    expect(model.detail).toEqual(unreadable("repowise status"));
    const llm = setupFixture({ model_available: false });
    const written = deriveSetup({ ...llm, model: { ...llm.model, docs_mode: "llm" } }, OPTS).optional[0]!;
    expect(written.status).toEqual({ key: "model.statusLlm" });
  });

  it("coverage_available false: no 'not found' state and no report action", () => {
    const coverage = deriveSetup(setupFixture({ coverage_available: false }), OPTS).optional[1]!;
    expect(coverage.status).toEqual({ key: "unreadable.status" });
    expect(coverage.detail).toEqual(unreadable("repowise coverage status"));
    expect(coverage.action).toBeNull();
  });

  it("checks_available false: flags the empty attention list as unknown", () => {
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
  const row = (view: ReturnType<typeof deriveSetup>, id: string) =>
    [...view.essentials, ...view.optional, ...view.depth].find((r) => r.id === id)!;

  it("anchors each row by the rule that raises it", () => {
    const view = deriveSetup(setupFixture(), OPTS);
    expect(row(view, "sync").anchors).toEqual(["sync_hook_missing"]);
    expect(row(view, "coverage").anchors).toEqual(["coverage_found"]);
    expect(row(view, "model").anchors).toEqual(["docs_model_ready"]);
    expect(row(view, "evidence").anchors).toEqual(["evidence_found", "runtime_missing"]);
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

  it("suggests distill once usage unlocks it, and leaves it quiet before", () => {
    expect(row(deriveSetup(setupFixture(), OPTS), "rewrite").tone).toBe("off");
    const unlocked = row(deriveSetup(withSteps([["distill_suggested"]]), OPTS), "rewrite");
    expect(unlocked.tone).toBe("found");
    expect(unlocked.status).toEqual({ key: "rewrite.statusSuggested" });
  });

  it("moves a suggested distill row from Optional to Suggested from your usage", () => {
    const quiet = deriveSetup(setupFixture(), OPTS);
    expect(quiet.optional.map((r) => r.id)).toContain("rewrite");
    expect(quiet.depth.map((r) => r.id)).not.toContain("rewrite");
    const suggested = deriveSetup(withSteps([["distill_suggested"]]), OPTS);
    expect(suggested.optional.map((r) => r.id)).not.toContain("rewrite");
    expect(suggested.depth.map((r) => r.id)).toContain("rewrite");
  });

  it("reads evidence as found, on, or none", () => {
    const found = row(deriveSetup(withSteps([["evidence_found", { details: [{ path: "prof.pprof", line: null, symbol: null, marker: null, severity: null, reason: "pprof", ref: null }] }]]), OPTS), "evidence");
    expect(found.tone).toBe("found");
    expect(found.action).toEqual({ kind: "prompt" });
    expect(found.files).toEqual(["prof.pprof"]);
    expect(found.buildPrompt!()).toContain("repowise evidence setup --format json");
    expect(row(deriveSetup(setupFixture(), { ...OPTS, evidenceConnected: true }), "evidence").tone).toBe("done");
    expect(row(deriveSetup(setupFixture(), OPTS), "evidence").tone).toBe("off");
    // Test runs alone keep the runtime_missing step open: the row is not done.
    const testsOnly = deriveSetup(withSteps([["runtime_missing", {}]]), { ...OPTS, evidenceConnected: true });
    expect(row(testsOnly, "evidence").tone).toBe("off");
  });

  it("reads an evidence step with no files as the error tracker, in core's words", () => {
    const impact = "The code reports errors to Sentry and none is stored.";
    const errors = row(deriveSetup(withSteps([["evidence_found", { details: [], impact }]]), OPTS), "evidence");
    expect(errors.tone).toBe("found");
    expect(errors.detail).toEqual({ text: impact });
    expect(errors.files).toEqual([]);
    expect(errors.buildPrompt!()).toContain("repowise evidence setup --format json");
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

describe("ladderPosition", () => {
  const steps = (...rules: string[]) => stepsFixture(rules.map((r) => stepFixture(r)));

  it("a model-documented index with few prose pages and no open docs row has no docs step", () => {
    // A model writes only the most-read pages (here 15% of them), so the page
    // share never reads done: the ladder's docs row decides.
    const s = doneFixture({
      model: { docs_mode: "llm", active_provider: "openai", configured_providers: ["openai"] },
      setup: steps("coverage_found", "settings_suggested", "decisions_unchecked"),
    });
    expect(ladderPosition(s)).toEqual({ agentDone: true, agentWaiting: false, syncOpen: false, docsOpen: false });
  });

  it("reads sync and docs from their Setup rows", () => {
    expect(ladderPosition(doneFixture({ setup: steps("docs_model_ready") }))).toMatchObject({
      syncOpen: false,
      docsOpen: true,
    });
    const syncOff = doneFixture({ setup: steps("sync_hook_missing", "docs_model_ready") });
    expect(ladderPosition(syncOff)).toMatchObject({ syncOpen: true, docsOpen: true });
  });

  it("agrees with the agent row: done once an agent has called, unknown when nothing reads", () => {
    expect(ladderPosition(setupFixture()).agentDone).toBe(false);
    expect(ladderPosition(doneFixture()).agentDone).toBe(true);
    expect(
      ladderPosition(setupFixture({ calls_available: false, agents_available: false })).agentDone,
    ).toBeNull();
  });

  it("is waiting while a registered agent has not called, as core's onboarding step says", () => {
    expect(ladderPosition(setupFixture()).agentWaiting).toBe(true);
    expect(ladderPosition(doneFixture()).agentWaiting).toBe(false);
    expect(ladderPosition(setupFixture({ agents: [] })).agentWaiting).toBe(false);
  });
});
