import { afterEach, describe, it, expect, vi } from "vitest";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { SWRConfig } from "swr";
import axe from "axe-core";
import type { ReactElement } from "react";
import { ImpactView, changeIdFromLink, changeLinkParam } from "../../src/blast-radius/impact-view.js";
import type { ImpactAdapter } from "../../src/blast-radius/impact-adapter.js";
import type {
  BlastRadiusResponse,
  ChangeBlastRadiusResponse,
  ChangeCandidatesResponse,
  ChangeHealthCheckResponse,
} from "@repowise-dev/types/blast-radius";
import { makeReview } from "./review-fixture.js";

const RESULT: BlastRadiusResponse = {
  structural_impact_score: 0.42,
  structural_impact_band: "localized",
  structural_impact_scale: {
    field: "structural_impact_score",
    kind: "heuristic_structural_score",
    unit: "normalized_points",
    range: { minimum: 0, maximum: 10 },
    measures: "indexed structural exposure",
    deterministic: true,
    calibration: { status: "uncalibrated", source: null },
    authoritative_for_change_review: false,
    runtime_breakage_probability: false,
  },
  overall_risk_score: 0.42,
  overall_risk_score_compatibility: {
    deprecated: true,
    replacement: "structural_impact_score",
    equivalent_value: true,
    historical_meaning: "uncalibrated 0-10 structural blast-radius heuristic",
  },
  direct_risks: [],
  transitive_affected: [],
  cochange_warnings: [],
  recommended_reviewers: [],
  test_gaps: [],
};

function makeAdapter(over: Partial<ImpactAdapter> = {}): ImpactAdapter {
  return {
    cacheKey: "repo-1",
    listHotspots: vi.fn(async () => [{ file_path: "src/hot.ts" }]),
    searchFiles: vi.fn(async () => []),
    analyze: vi.fn(async () => RESULT),
    ...over,
  };
}

function renderView(node: ReactElement) {
  return render(
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
      {node}
    </SWRConfig>,
  );
}

const CHANGES: ChangeCandidatesResponse = {
  working_tree_supported: true,
  default_id: "working-tree",
  changes: [
    {
      id: "working-tree",
      kind: "working_tree",
      label: "Uncommitted changes",
      title: "On main",
      author: null,
      committed_at: null,
      head_sha: null,
      base: null,
      ahead: null,
      files_changed: 2,
      is_current: true,
    },
    {
      id: "branch:feat/x",
      kind: "branch",
      label: "feat/x",
      title: "feat: x",
      author: "Dev",
      committed_at: null,
      head_sha: "a".repeat(40),
      base: "origin/main",
      ahead: 1,
      files_changed: 1,
      is_current: false,
    },
  ],
};

function changeResult(files: string[]): ChangeBlastRadiusResponse {
  return {
    ...RESULT,
    change_id: "x",
    changed_files: files,
    changed_files_total: files.length,
    transitive_affected: [{ path: "src/app.ts", depth: 1, via: files[0] ?? null }],
    affected_signals: [{ path: "src/app.ts", is_hotspot: true, health_score: 3.2, module: "src" }],
  };
}

async function openPicker(name: RegExp) {
  fireEvent.click(await screen.findByRole("button", { name }));
}

/** The dependents list is evidence at the foot of the page, folded until asked for. */
async function openReach() {
  fireEvent.click(await screen.findByRole("button", { name: /^Files that import the changed files/ }));
}

/** Run health check, Copy test command and Markdown for agents sit behind More. */
async function openMore() {
  fireEvent.click(await screen.findByRole("button", { name: "More" }));
}
async function runHealthCheck() {
  await openMore();
  fireEvent.click(await screen.findByRole("button", { name: /Run health check/ }));
}

function stubClipboard(writeText: (text: string) => Promise<void>) {
  const write = vi.fn(writeText);
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: write } });
  return write;
}

describe("ImpactView without a change list", () => {
  it("leads with picking files and analyzes the chosen hotspot", async () => {
    const adapter = makeAdapter();
    renderView(<ImpactView adapter={adapter} />);

    fireEvent.click(await screen.findByRole("button", { name: "Add hotspot src/hot.ts" }));
    fireEvent.click(screen.getByRole("button", { name: "Analyze these files" }));

    await waitFor(() =>
      expect(adapter.analyze).toHaveBeenCalledWith({ changedFiles: ["src/hot.ts"], maxDepth: 3 }),
    );
    // The verdict leads, with the agent prompt as the action.
    expect(await screen.findByRole("button", { name: /Copy review prompt/ })).toBeInTheDocument();
    expect(screen.getByText("Small change")).toBeInTheDocument();
  });

  it("cannot analyze an empty selection", async () => {
    const adapter = makeAdapter();
    renderView(<ImpactView adapter={adapter} />);
    expect(screen.getByRole("button", { name: "Analyze these files" })).toBeDisabled();
  });

  it("analyzes seeded files on arrival", async () => {
    const adapter = makeAdapter();
    renderView(<ImpactView adapter={adapter} initialFiles={["src/a.ts"]} />);
    await waitFor(() =>
      expect(adapter.analyze).toHaveBeenCalledWith({ changedFiles: ["src/a.ts"], maxDepth: 3 }),
    );
    expect(await screen.findByText("1 picked file")).toBeInTheDocument();
  });
});

describe("ImpactView with a change list", () => {
  it("opens the default change and switches from the picker", async () => {
    const analyzeChange = vi.fn(async ({ changeId }: { changeId: string }) =>
      changeResult(changeId === "working-tree" ? ["src/a.ts", "src/b.ts"] : ["src/core.ts"]),
    );
    const adapter = makeAdapter({
      listChanges: vi.fn(async () => CHANGES),
      analyzeChange,
      fileHref: (p) => `/files/${p}`,
    });
    renderView(<ImpactView adapter={adapter} />);

    await waitFor(() => expect(analyzeChange).toHaveBeenCalledWith({ changeId: "working-tree", maxDepth: 3 }));
    expect(await screen.findByText("2 files changed, no test found to run.")).toBeInTheDocument();
    // The importer is a weak-health hotspot: it is the first file to look at.
    expect(screen.getAllByRole("link", { name: "src/app.ts" })[0]).toHaveAttribute("href", "/files/src/app.ts");

    await openPicker(/Change under review: Uncommitted changes/);
    fireEvent.click(screen.getByRole("radio", { name: /Branches/ }));
    fireEvent.click(await screen.findByRole("button", { name: /feat\/x/ }));
    await waitFor(() => expect(analyzeChange).toHaveBeenCalledWith({ changeId: "branch:feat/x", maxDepth: 3 }));
    expect(await screen.findByText("1 file changed, no test found to run.")).toBeInTheDocument();
    expect(adapter.analyze).not.toHaveBeenCalled();
  });

  it("keeps the numbers on screen until the new pick's own arrive, and says it is reading", async () => {
    let release: () => void = () => {};
    const analyzeChange = vi.fn(({ changeId }: { changeId: string }) =>
      changeId === "working-tree"
        ? Promise.resolve(changeResult(["src/a.ts", "src/b.ts"]))
        : new Promise<ChangeBlastRadiusResponse>((resolve) => {
            release = () => resolve(changeResult(["src/core.ts"]));
          }),
    );
    renderView(
      <ImpactView adapter={makeAdapter({ listChanges: vi.fn(async () => CHANGES), analyzeChange })} />,
    );
    expect(await screen.findByText("2 files changed, no test found to run.")).toBeInTheDocument();

    await openPicker(/Change under review/);
    fireEvent.click(screen.getByRole("radio", { name: /Branches/ }));
    fireEvent.click(await screen.findByRole("button", { name: /feat\/x/ }));
    expect(await screen.findByText(/^Reading what depends on feat\/x/)).toBeInTheDocument();
    expect(screen.getByText("2 files changed, no test found to run.")).toBeInTheDocument();
    release();
    expect(await screen.findByText("1 file changed, no test found to run.")).toBeInTheDocument();
  });
});

describe("a slow read", () => {
  afterEach(() => vi.useRealTimers());

  it("says a first read can take a while, and starts that wait again for the next pick", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const analyzeChange = vi.fn(() => new Promise<ChangeBlastRadiusResponse>(() => {}));
    renderView(
      <ImpactView adapter={makeAdapter({ listChanges: vi.fn(async () => CHANGES), analyzeChange })} />,
    );
    const note = await screen.findByText(/^Reading what depends on/);
    expect(note).not.toHaveTextContent("can take a minute");
    // In steps: the note is on screen a moment before the effect that starts its timer runs.
    for (let i = 0; i < 20 && !note.textContent?.includes("can take a minute"); i++) {
      await act(() => vi.advanceTimersByTimeAsync(1_000));
    }
    expect(note).toHaveTextContent("can take a minute on a large repository.");

    await openPicker(/Change under review/);
    fireEvent.click(screen.getByRole("radio", { name: /Branches/ }));
    fireEvent.click(await screen.findByRole("button", { name: /feat\/x/ }));
    expect(await screen.findByText(/^Reading what depends on feat\/x/)).not.toHaveTextContent("can take a minute");
  });
});

describe("shareable change links", () => {
  it("round-trips wip, a branch and a full sha", () => {
    const sha = "c".repeat(40);
    for (const id of ["working-tree", "branch:feat/x", `commit:${sha}`]) {
      expect(changeIdFromLink(changeLinkParam(id))).toBe(id);
    }
    expect(changeLinkParam("working-tree")).toBe("wip");
    expect(changeLinkParam("branch:feat/x")).toBe("feat/x");
    // A branch named like the working tree or a sha keeps its prefix.
    expect(changeLinkParam("branch:wip")).toBe("branch:wip");
    expect(changeIdFromLink(changeLinkParam("branch:wip"))).toBe("branch:wip");
    expect(changeIdFromLink(changeLinkParam(`branch:${sha}`))).toBe(`branch:${sha}`);
  });

  it("opens the linked change instead of the default, and reports picks", async () => {
    const analyzeChange = vi.fn(async () => changeResult(["src/core.ts"]));
    const listChanges = vi.fn(async () => CHANGES);
    const onChangePicked = vi.fn();
    renderView(
      <ImpactView
        adapter={makeAdapter({ listChanges, analyzeChange })}
        initialChange="feat/x"
        onChangePicked={onChangePicked}
      />,
    );
    await waitFor(() => expect(analyzeChange).toHaveBeenCalledWith({ changeId: "branch:feat/x", maxDepth: 3 }));
    // The server is not asked to warm the default change the link does not open.
    expect(listChanges).toHaveBeenCalledWith({ warm: false });
    expect(analyzeChange).not.toHaveBeenCalledWith({ changeId: "working-tree", maxDepth: 3 });

    await openPicker(/Change under review: feat\/x/);
    fireEvent.click(screen.getByRole("radio", { name: /Working tree/ }));
    fireEvent.click(await screen.findByRole("button", { name: /Uncommitted changes/ }));
    expect(onChangePicked).toHaveBeenCalledWith("wip");
  });
});

describe("the module map", () => {
  const CORE = "packages/s/src/core/x.py";
  const s_ = (path: string) => `packages/s/src/${path}`;
  const analyze = () =>
    vi.fn(async () => ({
      ...RESULT,
      transitive_affected: [
        { path: s_("a/1.py"), depth: 1, via: CORE },
        { path: s_("b/1.py"), depth: 1, via: CORE },
        { path: s_("c/1.py"), depth: 2, via: s_("a/1.py") },
        ...Array.from({ length: 10 }, (_, i) => ({ path: s_(`z${i}/1.py`), depth: 2, via: CORE })),
        { path: "tests/test_x.py", depth: 1, via: CORE },
      ],
      affected_signals: [{ path: s_("a/1.py"), is_hotspot: false, health_score: 3, module: "packages/s" }],
    }));
  const view = () => renderView(<ImpactView adapter={makeAdapter({ analyze: analyze(), fileHref: (p) => `/f/${p}` })} initialFiles={[CORE]} />);
  const map = () => screen.findByRole("group", { name: "Modules this change reaches, by import distance" });
  const node = async (name: RegExp | string) => within(await map()).getByRole("button", { name });

  it("shows on arrival with every count agreeing, tests left out and said so", async () => {
    view();
    expect(await screen.findByText(/^13 files in 13 modules depend on this change/)).toBeInTheDocument();
    expect(await node("s/a: 1 file, 1 in poor health, 1 step away")).toBeInTheDocument();
    expect(within(await map()).queryByRole("button", { name: /test/ })).not.toBeInTheDocument();
    expect(screen.getByText("Not drawn: 1 test file that imports the change.")).toBeInTheDocument();
    // No list of files until a module is picked.
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("lists a picked module's files under the map, and closing returns to it", async () => {
    view();
    const a = await node(/^s\/a/);
    fireEvent.click(a);
    expect(a).toHaveAttribute("aria-pressed", "true");
    const table = screen.getByRole("table");
    expect(within(table).getByRole("link", { name: s_("a/1.py") })).toHaveAttribute("href", `/f/${s_("a/1.py")}`);
    expect(within(table).getByText("x.py")).toBeInTheDocument();
    expect(screen.getByText("On the index's shortest paths: 1 file through s/core.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(document.activeElement).toBe(a);
    expect(a).toHaveAttribute("aria-pressed", "false");
  });

  it("never says a changed file is unimported, and says most paths go through one file only as shortest paths", async () => {
    const other = s_("other/y.py");
    const hub = s_("a/hub.py");
    // `other` is imported by the hub too: the index names only the first of its imports.
    const rows = [{ path: hub, depth: 1, via: CORE }, ...Array.from({ length: 12 }, (_, i) => ({ path: s_(`b/${i}.py`), depth: 2, via: hub }))];
    const analyze = vi.fn(async () => ({ ...RESULT, transitive_affected: rows }));
    renderView(<ImpactView adapter={makeAdapter({ analyze })} initialFiles={[CORE, other]} />);
    expect(await screen.findByText("Not drawn: 1 changed file that adds no other file to the map, in s/other.")).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(/nothing imports|reached through one file/);
    expect(document.body).toHaveTextContent("The index's shortest path to 13 of the 13 files goes through hub.py in s/a.");
  });

  it("moves focus to the first row that Show all brings", async () => {
    const analyze = vi.fn(async () => ({ ...RESULT, transitive_affected: Array.from({ length: 14 }, (_, i) => ({ path: s_(`a/${String(i).padStart(2, "0")}.py`), depth: 1, via: CORE })) }));
    renderView(<ImpactView adapter={makeAdapter({ analyze, fileHref: (p) => `/f/${p}` })} initialFiles={[CORE]} />);
    fireEvent.click(await node(/^s\/a/));
    fireEvent.click(screen.getByRole("button", { name: "Show all 14" }));
    expect(document.activeElement).toHaveAccessibleName(s_("a/12.py"));
  });

  it("dims what a pointed module does not touch", async () => {
    view();
    const a = await node(/^s\/a/);
    // React listens for the pointer entering through the bubbling pointerover.
    fireEvent.pointerOver(a);
    expect(await node(/^s\/b/)).toHaveClass("opacity-[.26]");
    expect(await node(/^s\/core/)).not.toHaveClass("opacity-[.26]");
    fireEvent.pointerOut(a);
    expect(await node(/^s\/b/)).not.toHaveClass("opacity-[.26]");
  });

  it("is one tab stop with arrow keys, opens a folded column, and Escape clears the pick", async () => {
    view();
    const box = await map();
    expect(within(box).getAllByRole("button").filter((b) => b.tabIndex === 0)).toHaveLength(1);
    const core = await node(/^s\/core/);
    core.focus();
    fireEvent.keyDown(core, { key: "ArrowRight" });
    expect(document.activeElement).toHaveAccessibleName(/1 step away/);

    const more = await node(/^3 more modules/);
    expect(more).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(more);
    // Focus follows to the first module that was folded, so the keyboard never drops to the page.
    expect(document.activeElement).toHaveAccessibleName(/^s\/z\d.*2 steps away/);
    expect(within(box).queryByRole("button", { name: /more modules/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show fewer modules" }));
    expect(await node(/^3 more modules/)).toBeInTheDocument();

    const b = await node(/^s\/b/);
    fireEvent.click(b);
    fireEvent.keyDown(b, { key: "Escape" });
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("says why there is no map when nothing imports the change, or only tests do", async () => {
    const first = renderView(<ImpactView adapter={makeAdapter()} initialFiles={["docs/a.md"]} />);
    expect(await screen.findByText(/^No unchanged file in the index imports the changed files/)).toBeInTheDocument();
    first.unmount();
    const tests = vi.fn(async () => ({ ...RESULT, transitive_affected: [{ path: "tests/test_x.py", depth: 1, via: CORE }] }));
    renderView(<ImpactView adapter={makeAdapter({ analyze: tests })} initialFiles={[CORE]} />);
    expect(await screen.findByText(/^Outside the change, only 1 test file imports the changed files/)).toBeInTheDocument();
  });
});

describe("the prompts", () => {
  const reviewed = () =>
    makeAdapter({
      listChanges: vi.fn(async () => CHANGES),
      analyzeChange: vi.fn(async () => ({ ...changeResult(["src/a.ts", "src/b.ts"]), review: makeReview() })),
    });

  it("copies the test prompt on click and shows what was copied", async () => {
    const write = stubClipboard(async () => {});
    renderView(<ImpactView adapter={reviewed()} />);
    const button = await screen.findByRole("button", { name: "Copy test prompt" });
    fireEvent.click(button);
    const panel = await screen.findByRole("region", { name: "Test prompt" });
    expect(write.mock.calls[0]![0]).toMatch(/^Test this change and fix what it broke\./);
    expect(panel).toHaveTextContent("Copied. Paste it into your agent.");
    expect(panel).toHaveTextContent("## Run, in this order");
    fireEvent.click(within(panel).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("region", { name: "Test prompt" })).not.toBeInTheDocument();
    expect(document.activeElement).toBe(button);
  });

  it("says so when the browser refuses the copy, with the text to select", async () => {
    stubClipboard(async () => {
      throw new Error("denied");
    });
    renderView(<ImpactView adapter={reviewed()} />);
    fireEvent.click(await screen.findByRole("button", { name: "Copy review prompt" }));
    const panel = await screen.findByRole("region", { name: "Review prompt" });
    expect(panel).toHaveTextContent("Copying was refused here. Select the text below.");
    expect(panel).toHaveTextContent("Review this change before it lands.");
  });

  it("copies the closest test command from More", async () => {
    const write = stubClipboard(async () => {});
    renderView(<ImpactView adapter={reviewed()} />);
    await openMore();
    fireEvent.click(await screen.findByRole("button", { name: /Copy test command/ }));
    await waitFor(() => expect(write).toHaveBeenCalledWith("pytest tests/test_a.py tests/test_b.py"));
  });
});

describe("change links", () => {
  it("reads every picker id pasted as is, so ?change=commit:<sha> opens the commit", () => {
    const sha = "e".repeat(40);
    for (const id of [`commit:${sha}`, "branch:feat/x", "mr:7", "pr:9", "working-tree"]) {
      expect(changeIdFromLink(id)).toBe(id);
      expect(changeIdFromLink(changeLinkParam(id))).toBe(id);
    }
    // A branch named like a picker id keeps its prefix both ways.
    expect(changeLinkParam("branch:working-tree")).toBe("branch:working-tree");
    expect(changeIdFromLink(changeLinkParam("branch:working-tree"))).toBe("branch:working-tree");
    // A malformed commit id stays a branch name rather than a bad commit.
    expect(changeIdFromLink("commit:abc")).toBe("branch:commit:abc");
  });

  it("passes mr:<n>, pr:<n> and their pinned form through both ways, never as a branch", () => {
    const pinned = `mr:7@${"a".repeat(40)}...${"b".repeat(40)}`;
    for (const id of ["mr:7", "pr:123", pinned]) {
      expect(changeIdFromLink(id)).toBe(id);
      expect(changeLinkParam(id)).toBe(id);
    }
    // A branch literally named like a request number keeps the branch reading.
    expect(changeIdFromLink("pr-123")).toBe("branch:pr-123");
    expect(changeIdFromLink("mr:07")).toBe("branch:mr:07");
  });

  it("names an unlisted request from its link and a resolved one by the forge's reference and title", async () => {
    const { changeFor } = await import("../../src/blast-radius/impact-view.js");
    const { changeName, changeMeta } = await import("../../src/blast-radius/change-picker.js");
    const unlisted = changeFor("mr:7", [])!;
    expect([unlisted.kind, unlisted.label, unlisted.change_term]).toEqual(["change_request", "Merge request 7", "merge request"]);
    const pinned = changeFor(`pr:3@${"a".repeat(40)}...${"b".repeat(40)}`, [])!;
    expect([pinned.label, pinned.base_sha, pinned.head_sha]).toEqual(["Pull request 3", "a".repeat(40), "b".repeat(40)]);
    const resolved = { ...unlisted, label: "!7", title: "Tune the core", author: "Dev", files_changed: 4 };
    expect(changeName(resolved)).toBe("!7 Tune the core");
    expect(changeMeta(resolved)).toContain("Dev");
    expect(changeMeta(resolved)).toContain("4 files");
  });
});

describe("a merge request opened from a link", () => {
  it("shows the forge's name for it and pins the link to the commits read", async () => {
    const base = "a".repeat(40);
    const head = "b".repeat(40);
    const pinned = `mr:7@${base}...${head}`;
    const analyzeChange = vi.fn(async () => ({
      ...changeResult(["src/core.ts"]),
      change_id: pinned,
      change: {
        id: pinned,
        kind: "change_request" as const,
        label: "!7",
        title: "Tune the core",
        author: "Dev",
        committed_at: null,
        head_sha: head,
        base: "origin/main",
        base_sha: base,
        number: 7,
        change_term: "merge request",
        ahead: null,
        files_changed: 1,
        is_current: false,
      },
    }));
    const onChangePicked = vi.fn();
    const adapter = makeAdapter({ listChanges: vi.fn(async () => CHANGES), analyzeChange });
    renderView(<ImpactView adapter={adapter} initialChange="mr:7" onChangePicked={onChangePicked} />);

    await waitFor(() => expect(analyzeChange).toHaveBeenCalledWith({ changeId: "mr:7", maxDepth: 3 }));
    expect(await screen.findByRole("button", { name: /Change under review: !7 Tune the core/ })).toBeInTheDocument();
    await waitFor(() => expect(onChangePicked).toHaveBeenCalledWith(pinned));
    expect(onChangePicked).toHaveBeenCalledTimes(1);
  });
});

describe("a host with no checkout", () => {
  it("offers commits only, hides the working tree and the health check, and opens a commit", async () => {
    const commit = {
      id: `commit:${"b".repeat(40)}`,
      kind: "commit" as const,
      label: "bbbbbbbb",
      title: "Fix the cache",
      author: "Dev",
      committed_at: null,
      head_sha: "b".repeat(40),
      base: null,
      ahead: null,
      files_changed: 3,
      is_current: false,
    };
    const analyzeChange = vi.fn(async () => changeResult(["src/core.ts"]));
    const checkHealth = vi.fn();
    const adapter = makeAdapter({
      listChanges: vi.fn(async () => ({ working_tree_supported: false, default_id: commit.id, changes: [commit] })),
      analyzeChange,
      checkHealth,
    });
    renderView(<ImpactView adapter={adapter} />);
    await waitFor(() => expect(analyzeChange).toHaveBeenCalledWith({ changeId: commit.id, maxDepth: 3 }));
    await openPicker(/Change under review: Fix the cache/);
    expect(screen.getByRole("radio", { name: /Commits/ })).toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: /Working tree/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "More" })).not.toBeInTheDocument();
    expect(await screen.findByText(/this server has no checkout/)).toBeInTheDocument();
  });

  it("does not say a server has no checkout while its change list is still loading", async () => {
    const commit = { ...CHANGES.changes[1]!, id: `commit:${"c".repeat(40)}`, kind: "commit" as const, label: "cccccccc" };
    let answer: (v: ChangeCandidatesResponse) => void = () => {};
    const listChanges = vi.fn(() => new Promise<ChangeCandidatesResponse>((r) => (answer = r)));
    const adapter = makeAdapter({
      listChanges,
      analyzeChange: vi.fn(async () => ({ ...changeResult(["src/core.ts"]), change: commit })),
      checkHealth: vi.fn(),
    });
    renderView(<ImpactView adapter={adapter} initialChange={"c".repeat(40)} />);
    // A change opened from a link is analyzed before the list answers.
    expect(await screen.findByText(/code health \(not run on this change yet\)/)).toBeInTheDocument();
    expect(screen.queryByText(/this server has no checkout/)).not.toBeInTheDocument();
    answer({ ...CHANGES, health_check_supported: true, changes: [...CHANGES.changes, commit] });
    await openMore();
    expect(await screen.findByRole("button", { name: /Run health check/ })).toBeInTheDocument();
    expect(screen.queryByText(/this server has no checkout/)).not.toBeInTheDocument();
  });

  it("says why the check is not offered when the change list fails", async () => {
    const commit = { ...CHANGES.changes[1]!, id: `commit:${"c".repeat(40)}`, kind: "commit" as const, label: "cccccccc" };
    const adapter = makeAdapter({
      listChanges: vi.fn().mockRejectedValue(new Error("API error 500: boom")),
      analyzeChange: vi.fn(async () => ({ ...changeResult(["src/core.ts"]), change: commit })),
      checkHealth: vi.fn(),
    });
    renderView(
      <SWRConfig value={{ shouldRetryOnError: false }}>
        <ImpactView adapter={adapter} initialChange={"c".repeat(40)} />
      </SWRConfig>,
    );
    expect(await screen.findByText(/the list of changes did not load/)).toBeInTheDocument();
    expect(screen.queryByText(/this server has no checkout/)).not.toBeInTheDocument();
    expect(screen.queryByText(/not run on this change yet/)).not.toBeInTheDocument();
  });
});

describe("a change that fails to open", () => {
  it("says a missing change is gone, keeps the picker, and offers a retry for other failures", async () => {
    const analyzeChange = vi
      .fn()
      .mockRejectedValueOnce(Object.assign(new Error("API error 404: unknown branch 'commit:x'"), { status: 404 }))
      .mockRejectedValueOnce(new Error("API error 500: boom"))
      .mockResolvedValue(changeResult(["src/core.ts"]));
    const adapter = makeAdapter({ listChanges: vi.fn(async () => CHANGES), analyzeChange });
    renderView(<ImpactView adapter={adapter} />);
    expect(await screen.findByText(/not in this repository any more/)).toBeInTheDocument();
    expect(screen.queryByText(/API error/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();

    await openPicker(/Change under review/);
    fireEvent.click(screen.getByRole("radio", { name: /Branches/ }));
    fireEvent.click(await screen.findByRole("button", { name: /feat\/x/ }));
    expect(await screen.findByText("boom")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("1 file changed, no test found to run.")).toBeInTheDocument();
  });
});

describe("what the page counts", () => {
  it("never calls a file new since the last index untested, says so once, and counts only changed files with no test", async () => {
    const analyze = vi.fn(async () => ({
      ...RESULT,
      transitive_affected: [{ path: "src/dep.py", depth: 1, via: "src/old.py" }],
      test_gaps: ["src/new.py", "src/old.py", "src/dep.py"],
      affected_signals: [
        { path: "src/new.py", is_hotspot: null, health_score: null, module: null, indexed: false },
        { path: "src/old.py", is_hotspot: false, health_score: 8, module: "src", indexed: true },
        { path: "src/dep.py", is_hotspot: false, health_score: 8, module: "src", indexed: true },
      ],
      changed_owners: [{ email: "a@x.dev", name: "Ann", files: 1 }],
    }));
    renderView(<ImpactView adapter={makeAdapter({ analyze })} initialFiles={["src/new.py", "src/old.py"]} />);
    // The map's note and the list of what was not checked say the same count.
    expect(await screen.findByText(/^1 changed file is newer than the index, so what it reaches is not known/)).toBeInTheDocument();
    expect(screen.getByText(/reach, health and owners \(1 changed file newer than the index\)/)).toBeInTheDocument();
    expect(screen.getByText("The other 1 has no owner on record.")).toBeInTheDocument();
    // Whether a dependent is tested is not about this change: only the changed file is marked.
    expect(screen.getAllByText(/no test found, changed here/)).toHaveLength(1);
    expect(screen.queryByText(/no test found, imports the change/)).not.toBeInTheDocument();
    expect(screen.getByText("1 changed file with no test found.")).toBeInTheDocument();
  });
});

describe("a server that pages the reached files", () => {
  const SUMMARY = { files: 3000, tests: 0, direct: 2000, modules: 1, max_depth: 2, imported: ["src/core.ts"], by_depth: [2000, 1000] };

  function paged(rows: string[], over: Partial<ChangeBlastRadiusResponse> = {}): ChangeBlastRadiusResponse {
    return {
      ...changeResult(["src/core.ts"]),
      transitive_affected: rows.map((path) => ({ path, depth: 1, via: null })),
      affected_signals: [],
      transitive_total: 3000,
      next_offset: rows.length,
      reach_summary: SUMMARY,
      ...over,
    };
  }

  const edge = (path: string) => ({ path, depth: 1, via: "src/core.ts" });

  it("counts every file from the first page, then reads the whole reach once for the map, and more on request", async () => {
    const analyzeChange = vi.fn(async (input: { offset?: number; withGraph?: boolean }) => {
      if (!input.withGraph) return { ...paged(["src/a.ts"]), review: makeReview() };
      return input.offset
        ? paged([], { transitive_affected: [edge("src/c.ts")], next_offset: null })
        : paged([], { transitive_affected: [edge("src/a.ts"), edge("src/b.ts")], next_offset: 2 });
    });
    renderView(<ImpactView adapter={makeAdapter({ listChanges: vi.fn(async () => CHANGES), analyzeChange })} />);

    expect(await screen.findByText(/Drawn from the nearest 2 of 3,000 files/)).toBeInTheDocument();
    expect(analyzeChange).toHaveBeenCalledTimes(2);
    expect(analyzeChange).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 0, limit: 5000, withGraph: true }));
    // The figure and the sentence are of every file, never of the page; the first answer's review stays.
    expect(screen.getAllByText("3,000").length).toBeGreaterThan(0);
    expect(screen.getByText("3,000 files depend on this change.")).toBeInTheDocument();
    expect(screen.getByText("Run 2 test files, the rest can be skipped.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Read more files" }));
    expect(await screen.findByText(/Drawn from the nearest 3 of 3,000 files/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Read more files" })).not.toBeInTheDocument();
  });

  it("keeps the page when the map cannot be read, and reads it again on request", async () => {
    let fail = true;
    const analyzeChange = vi.fn(async (input: { withGraph?: boolean }) => {
      if (input.withGraph && fail) throw new Error("API error 500: boom");
      return paged([], { transitive_affected: [input.withGraph ? edge("src/a.ts") : { ...edge("src/a.ts"), via: null }] });
    });
    renderView(<ImpactView adapter={makeAdapter({ listChanges: vi.fn(async () => CHANGES), analyzeChange })} />);
    fireEvent.click(await screen.findByRole("button", { name: "Try again" }).then((b) => ((fail = false), b)));
    expect(await screen.findByRole("group", { name: /Modules this change reaches/ })).toBeInTheDocument();
  });
});

describe("a first page of tests only", () => {
  const tests = { path: "tests/test_a.ts", depth: 1, via: "src/core.ts" };
  const page = (over: Partial<ChangeBlastRadiusResponse>): ChangeBlastRadiusResponse => ({
    ...changeResult(["src/core.ts"]),
    affected_signals: [{ path: tests.path, is_test: true } as never],
    transitive_affected: [tests],
    transitive_total: 2,
    next_offset: 1,
    ...over,
  });

  it.each([
    ["with the server's counts", { files: 1, tests: 1, direct: 0, modules: 1, max_depth: 2, imported: ["src/core.ts"], by_depth: [0, 1] }],
    ["without them", undefined],
  ])("still offers to read on, %s", async (_name, reach_summary) => {
    const analyzeChange = vi.fn(async (input: { offset?: number }) => (input.offset ? page({ transitive_affected: [{ path: "src/late.ts", depth: 2, via: tests.path }], next_offset: null, reach_summary } as never) : page({ reach_summary } as never)));
    renderView(<ImpactView adapter={makeAdapter({ listChanges: vi.fn(async () => CHANGES), analyzeChange })} />);
    expect(await screen.findByText(/No source file is among the nearest 1 of 2 files/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Read more files" }));
    expect(await screen.findByText(/goes straight through a test file/)).toBeInTheDocument();
  });
});

describe("a cut test list", () => {
  it("says how many of the recommended tests it lists", async () => {
    const rec = (i: number) => ({
      test_id: `tests/test_${i}.py`,
      test_file: `tests/test_${i}.py`,
      repository_id: "repo-1",
      repository: "app",
      basis: "inferred" as const,
      bases: ["inferred" as const],
      source_files: ["src/core.ts"],
      evidence: [],
    });
    const freshness = { status: "unknown" as const, reason: null, ingested_commit: null, indexed_commit: null };
    const analyze = vi.fn(async (): Promise<BlastRadiusResponse> => ({
      ...RESULT,
      test_impact: {
        recommendations: [rec(1), rec(2)],
        recommendations_total: 150,
        recommendations_emitted: 2,
        recommendations_truncated: true,
        recommendations_omitted: 148,
        recommendations_by_primary_basis: { measured: 0, inferred: 150 },
        files: [],
        files_total: 1,
        files_without_measured_tests: [],
        unknown_files: [],
        coverage: {
          status: "unavailable" as const,
          reason: null,
          map_present: false,
          pair_count: 0,
          test_count: 0,
          source_file_count: 0,
          changed_files_total: 1,
          changed_files_with_measured_tests: 0,
          changed_files_without_measured_tests: 1,
          ingested_at: null,
          source_format: null,
          freshness,
        },
        inference: {
          status: "available" as const,
          reason: null,
          changed_files_total: 1,
          changed_files_with_candidates: 1,
          candidates_before_dedup: 150,
        },
        analysis: { status: "partial" as const, stale: false, partial: true, degraded: false, basis_categories: ["inferred" as const] },
      },
    }));
    renderView(<ImpactView adapter={makeAdapter({ analyze })} initialFiles={["src/core.ts"]} />);
    expect(await screen.findByText("Run 150 tests.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show tests" }));
    expect(screen.getByText("The first 2 of 150 are listed.")).toBeInTheDocument();
  });
});

describe("Markdown for agents", () => {
  it("links the shown change's review, with the health check once it has run", async () => {
    const check = {
      change_id: "working-tree",
      revspec: "working tree",
      status: "complete",
      explanation: null,
      scope: {},
      skipped: {},
      gate: { passed: true, verdict: "pass" as const, fail_on: "introduced", fail_at: "high", failing_count: 0, warning_count: 0, note_count: 0, notes: [] },
      findings: [],
    };
    const changeMarkdownHref = vi.fn(
      ({ changeId, maxDepth, healthCheck }: { changeId: string; maxDepth: number; healthCheck: boolean }) =>
        `/md?change=${changeId}&depth=${maxDepth}${healthCheck ? "&health" : ""}`,
    );
    const adapter = makeAdapter({
      listChanges: vi.fn(async () => CHANGES),
      analyzeChange: vi.fn(async () => changeResult(["src/a.ts"])),
      checkHealth: vi.fn(async () => check),
      changeMarkdownHref,
    });
    renderView(<ImpactView adapter={adapter} />);

    await openMore();
    const link = await screen.findByRole("link", { name: /Markdown for agents/ });
    expect(link).toHaveAttribute("href", "/md?change=working-tree&depth=3");
    fireEvent.click(screen.getByRole("button", { name: /Run health check/ }));
    await screen.findByRole("heading", { name: "Health check" });
    await openMore();
    await waitFor(() =>
      expect(screen.getByRole("link", { name: /Markdown for agents/ })).toHaveAttribute(
        "href",
        "/md?change=working-tree&depth=3&health",
      ),
    );
  });

  it("is absent for a host without the route", async () => {
    const adapter = makeAdapter({
      listChanges: vi.fn(async () => CHANGES),
      analyzeChange: vi.fn(async () => changeResult(["src/a.ts"])),
    });
    renderView(<ImpactView adapter={adapter} />);
    expect(await screen.findByRole("button", { name: /Copy review prompt/ })).toBeInTheDocument();
    // Nothing else to offer either, so there is no More.
    expect(screen.queryByRole("button", { name: "More" })).toBeNull();
  });
});

describe("the change review leads", () => {
  function reviewed(over: Partial<ChangeBlastRadiusResponse>) {
    return makeAdapter({
      listChanges: vi.fn(async () => CHANGES),
      analyzeChange: vi.fn(async () => ({ ...changeResult(["src/a.ts", "src/b.ts"]), ...over })),
      checkHealth: vi.fn(),
    });
  }

  it("keeps the change's size out of the lede, and says the review's own tests in one line", async () => {
    renderView(<ImpactView adapter={reviewed({ review: makeReview() })} />);
    expect(await screen.findByText("2 files changed, 2 test files to run.")).toBeInTheDocument();
    // The size ranks the diff, not what to do: it waits in a fold, with no priority badge.
    expect(screen.queryByText(/Larger than 82%/)).not.toBeInTheDocument();
    expect(screen.queryByText("Elevated")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^Change size/ }));
    expect(screen.getByText(/Larger than 82% of this repo's recent commits, by size and spread\./)).toBeInTheDocument();
    // One line for the tests; the command and the list open on request.
    expect(screen.getByText("Run 2 test files, the rest can be skipped.")).toBeInTheDocument();
    expect(screen.queryByText("pytest tests/test_a.py tests/test_b.py")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show tests" }));
    expect(screen.getByText("pytest tests/test_a.py tests/test_b.py")).toBeInTheDocument();
    expect(screen.getByText("Runs all 2.")).toBeInTheDocument();
    // The health check has not run yet, and the page says so.
    expect(screen.getByText(/code health \(not run on this change yet\)/)).toBeInTheDocument();
  });

  it("says the whole suite is to run, with the reason, when the selection could not narrow it", async () => {
    const reason = "conftest.py changed: every test under tests/ imports it; 40 test file(s) run for it.";
    const review = makeReview({
      tests: { status: "run_all", run_all: true, reasons: [reason], reasons_total: 3, tests_to_run: ["tests/a.py"], total: 40, tests_to_run_kind: "test_file" },
      commands: [],
    });
    renderView(<ImpactView adapter={reviewed({ review })} />);
    expect(await screen.findByText("2 files changed, the whole test suite to run.")).toBeInTheDocument();
    expect(screen.getByText("Run all tests, 1 file first.")).toBeInTheDocument();
    expect(screen.getByText(/conftest\.py changed\. 2 more reasons are under Show tests\./)).toBeInTheDocument();
    expect(screen.getByText(/test selection \(could not narrow the list\)/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show tests" }));
    expect(screen.getByText(/every test under tests\/ imports it; 40 test files run for it\./)).toBeInTheDocument();
    expect(screen.getByText(/^No command is known here/)).toBeInTheDocument();
    // Nothing claims a command that is not there.
    expect(screen.queryByText(/command runs/)).not.toBeInTheDocument();
  });

  it("says not ranked in its fold, never a raw score, when there are too few commits to rank against", async () => {
    const review = makeReview({ risk: { risk_percentile: null, review_priority: null, baseline_sample_size: 3 } });
    renderView(<ImpactView adapter={reviewed({ review })} />);
    const fold = await screen.findByRole("button", { name: /^Change size/ });
    expect(fold).toHaveTextContent("not ranked");
    fireEvent.click(fold);
    expect(screen.getByText(/Not ranked: 3 scored commits in this repo, too few to rank against\./)).toBeInTheDocument();
    expect(screen.queryByText(/^Change risk \d/)).not.toBeInTheDocument();
  });

  it("names a review the server could not build as not measured, not as clean", async () => {
    renderView(<ImpactView adapter={reviewed({ review: null, review_unavailable: "The change could not be scored: no git." })} />);
    expect(
      await screen.findByText(/change size and test selection \(The change could not be scored: no git\)/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Larger than/)).not.toBeInTheDocument();
  });
});

describe("accessibility", () => {
  const CHECK: ChangeHealthCheckResponse = {
    change_id: "working-tree",
    revspec: "HEAD",
    status: "complete",
    explanation: null,
    scope: {},
    skipped: {},
    gate: { passed: false, verdict: "fail", fail_on: "introduced", fail_at: "high", failing_count: 1, warning_count: 0, note_count: 0, notes: [] },
    findings: [
      { source: "health", rule: "deep_nesting", level: "error", file_path: "src/a.py", line_number: 3, symbol: null, message: "Deep nesting", fingerprint: "1", change_kind: "introduced", severity: "high" },
    ],
  };
  const analyzeChange = () =>
    vi.fn(async () => ({
      ...changeResult(["packages/s/src/core/x.py"]),
      transitive_affected: [
        { path: "packages/s/src/a/1.py", depth: 1, via: "packages/s/src/core/x.py" },
        { path: "packages/s/src/b/1.py", depth: 2, via: "packages/s/src/a/1.py" },
      ],
      affected_signals: [{ path: "packages/s/src/a/1.py", is_hotspot: true, health_score: 3, module: "packages/s" }],
    }));

  // jsdom computes no layout, so contrast is checked on the tokens instead (scripts/contrast-check.py);
  // landmarks belong to the host page, not this view.
  const violations = async () => {
    const r = await axe.run(document.body, { rules: { "color-contrast": { enabled: false }, region: { enabled: false } } });
    return r.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
  };

  it("passes axe on a reviewed change with its health check", async () => {
    const adapter = makeAdapter({
      listChanges: vi.fn(async () => ({ ...CHANGES, health_check_supported: true })),
      analyzeChange: analyzeChange(),
      checkHealth: vi.fn(async () => CHECK),
    });
    renderView(<ImpactView adapter={adapter} />);
    await runHealthCheck();
    await screen.findByText("Deep nesting");
    // The check joins the figures: files it found worse, in the verdict's ink, with the verdict word.
    expect(screen.getByText("1 worse")).toBeInTheDocument();
    expect(screen.getByText("fail")).toBeInTheDocument();
    // The dependents list is folded evidence: open it so axe reads it too.
    await openReach();
    fireEvent.click(await screen.findByRole("button", { name: /^s\/a.*1 step away/ }));
    fireEvent.click(screen.getByRole("button", { name: "Copy test prompt" }));
    await screen.findByRole("region", { name: "Test prompt" });
    expect(await violations()).toEqual([]);
    // The open picker renders in a portal; it is checked too.
    await openPicker(/Change under review/);
    expect(await violations()).toEqual([]);
  });

  it("passes axe on the files form and on a change that fails to open", async () => {
    const first = renderView(<ImpactView adapter={makeAdapter()} />);
    await screen.findByRole("button", { name: "Add hotspot src/hot.ts" });
    expect(await violations()).toEqual([]);
    first.unmount();
    const analyzeChange = vi.fn().mockRejectedValue(new Error("API error 500: boom"));
    renderView(<ImpactView adapter={makeAdapter({ listChanges: vi.fn(async () => CHANGES), analyzeChange })} />);
    await screen.findByText("boom");
    expect(await violations()).toEqual([]);
  });

  it("names each finding's severity in words and announces only the outcomes", async () => {
    const adapter = makeAdapter({
      listChanges: vi.fn(async () => ({ ...CHANGES, health_check_supported: true })),
      analyzeChange: analyzeChange(),
      checkHealth: vi.fn(async () => CHECK),
    });
    renderView(<ImpactView adapter={adapter} />);
    await runHealthCheck();
    await screen.findByText("Deep nesting");
    expect(screen.getByText("High")).not.toHaveClass("sr-only");
    const said = screen.getAllByRole("status").map((s) => s.textContent);
    expect(said).toEqual(expect.arrayContaining(["Review ready.", "Health check: Fail, 1 failing, 0 warnings."]));
  });
});

describe("a review read on its own", () => {
  it("shows the blast radius first, with a labelled placeholder for the tests until the review lands", async () => {
    let answer: (r: { change_id: string; review: ReturnType<typeof makeReview> }) => void = () => {};
    const reviewChange = vi.fn(() => new Promise<{ change_id: string; review: ReturnType<typeof makeReview> }>((r) => (answer = r)));
    const analyzeChange = vi.fn(async () => changeResult(["src/a.ts", "src/b.ts"]));
    renderView(
      <ImpactView adapter={makeAdapter({ listChanges: vi.fn(async () => CHANGES), analyzeChange, reviewChange })} />,
    );

    // Shown, and announced through the region's status.
    expect(await screen.findAllByText("Scoring the change and selecting its tests...")).toHaveLength(2);
    expect(analyzeChange).toHaveBeenCalledWith({ changeId: "working-tree", maxDepth: 3, review: false, limit: 5000, withGraph: true });
    // Asked for once the blast radius is on screen, with the id the analysis returned.
    await waitFor(() => expect(reviewChange).toHaveBeenCalledWith("x"));
    // Nothing unmeasured, and no test count, is claimed while it is still being read.
    expect(screen.queryByText("Change size and test selection")).not.toBeInTheDocument();
    expect(screen.getByText("2 files changed, its tests still being selected.")).toBeInTheDocument();

    // A prompt asked for meanwhile says it is waiting, and fills in when the tests land.
    fireEvent.click(screen.getByRole("button", { name: "Copy test prompt" }));
    const panel = screen.getByRole("region", { name: "Test prompt" });
    expect(panel).toHaveTextContent("Being written");

    answer({ change_id: "working-tree", review: makeReview() });
    await waitFor(() => expect(panel).toHaveTextContent("Ready to copy."));
    expect(await screen.findByText("Run 2 test files, the rest can be skipped.")).toBeInTheDocument();
    expect(screen.queryAllByText("Scoring the change and selecting its tests...")).toHaveLength(0);
    expect(screen.getByText("2 files changed, 2 test files to run.")).toBeInTheDocument();
  });

  it("reviews a merge request opened by number at the commits its analysis pinned", async () => {
    const pinned = `mr:7@${"a".repeat(40)}...${"b".repeat(40)}`;
    const reviewChange = vi.fn(async () => ({ change_id: pinned, review: makeReview() }));
    const analyzeChange = vi.fn(async () => ({ ...changeResult(["src/core.ts"]), change_id: pinned }));
    renderView(
      <ImpactView
        adapter={makeAdapter({ listChanges: vi.fn(async () => CHANGES), analyzeChange, reviewChange })}
        initialChange="mr:7"
      />,
    );

    expect(await screen.findByText("Run 2 test files, the rest can be skipped.")).toBeInTheDocument();
    expect(reviewChange).toHaveBeenCalledTimes(1);
    expect(reviewChange).toHaveBeenCalledWith(pinned);
  });
});

describe("what a host adds to the view", () => {
  const listing = () => makeAdapter({ listChanges: vi.fn(async () => CHANGES), analyzeChange: vi.fn(async () => changeResult(["src/a.ts", "src/b.ts"])) });

  it("leads with the host's verdict for the change on screen, the view's figures under it as live reach", async () => {
    const leadVerdict = vi.fn((c: { id: string }) => (c.id === "working-tree" ? <p>Host verdict: 2 points</p> : null));
    renderView(<ImpactView adapter={listing()} leadVerdict={leadVerdict} />);

    expect(await screen.findByText("Host verdict: 2 points")).toBeInTheDocument();
    expect(leadVerdict).toHaveBeenCalledWith(expect.objectContaining({ id: "working-tree" }));
    // The view's own status line gives way; its figures stay, named by what they measure.
    expect(screen.queryByText("2 files changed, no test found to run.")).not.toBeInTheDocument();
    expect(screen.getByText("Live reach")).toBeInTheDocument();
    expect(screen.getByText("Files that import them")).toBeInTheDocument();
  });

  it("asks for the verdict of the change the numbers belong to, not a pick still being read", async () => {
    let release: () => void = () => {};
    const analyzeChange = vi.fn(({ changeId }: { changeId: string }) =>
      changeId === "working-tree"
        ? Promise.resolve(changeResult(["src/a.ts", "src/b.ts"]))
        : new Promise<ChangeBlastRadiusResponse>((resolve) => {
            release = () => resolve(changeResult(["src/core.ts"]));
          }),
    );
    const leadVerdict = vi.fn((c: { id: string }) => <p>{`Verdict for ${c.id}`}</p>);
    renderView(
      <ImpactView adapter={makeAdapter({ listChanges: vi.fn(async () => CHANGES), analyzeChange })} leadVerdict={leadVerdict} />,
    );
    expect(await screen.findByText("Verdict for working-tree")).toBeInTheDocument();

    await openPicker(/Change under review/);
    fireEvent.click(screen.getByRole("radio", { name: /Branches/ }));
    fireEvent.click(await screen.findByRole("button", { name: /feat\/x/ }));
    expect(await screen.findByText(/^Reading what depends on feat\/x/)).toBeInTheDocument();
    expect(screen.getByText("Verdict for working-tree")).toBeInTheDocument();
    expect(leadVerdict).not.toHaveBeenCalledWith(expect.objectContaining({ id: "branch:feat/x" }));
    release();
    expect(await screen.findByText("Verdict for branch:feat/x")).toBeInTheDocument();
  });

  it("keeps its own status line when the host has no verdict for the change", async () => {
    renderView(<ImpactView adapter={listing()} leadVerdict={() => null} />);
    expect(await screen.findByText("2 files changed, no test found to run.")).toBeInTheDocument();
    expect(screen.queryByText("Live reach")).not.toBeInTheDocument();
  });

  it("asks for no verdict for hand-picked files", async () => {
    const leadVerdict = vi.fn(() => <p>Host verdict</p>);
    renderView(<ImpactView adapter={makeAdapter()} initialFiles={["src/a.ts"]} leadVerdict={leadVerdict} />);
    expect(await screen.findByRole("button", { name: /Copy review prompt/ })).toBeInTheDocument();
    expect(leadVerdict).not.toHaveBeenCalled();
    expect(screen.queryByText("Host verdict")).not.toBeInTheDocument();
  });

  it("marks each listed change with the host's badge and shows its footer under the list", async () => {
    const changeBadge = (c: { id: string }) => (c.id === "branch:feat/x" ? <span>Safe to merge</span> : null);
    renderView(
      <ImpactView adapter={listing()} changeBadge={changeBadge} pickerFooter={<a href="/all">All changes</a>} />,
    );
    await openPicker(/Change under review: Uncommitted changes/);
    expect(screen.getByRole("link", { name: "All changes" })).toHaveAttribute("href", "/all");
    fireEvent.click(screen.getByRole("radio", { name: /Branches/ }));
    // The badge is part of the row's name, so a screen reader hears it with the change.
    expect(await screen.findByRole("button", { name: /feat\/x.*Safe to merge/ })).toBeInTheDocument();
  });

  it("renders the picker rows as before with no badge", async () => {
    renderView(<ImpactView adapter={listing()} />);
    await openPicker(/Change under review: Uncommitted changes/);
    const row = screen.getByRole("button", { name: /^Uncommitted changes/ });
    expect(row).not.toHaveClass("flex");
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("shows the host's empty state in place of its own when nothing is picked", async () => {
    const listChanges = vi.fn(async () => ({ ...CHANGES, default_id: null, changes: [] }));
    renderView(
      <ImpactView
        adapter={makeAdapter({ listChanges, analyzeChange: vi.fn() })}
        emptyState={<p>Sign in to review this repository's pull requests</p>}
      />,
    );
    expect(await screen.findByText("Sign in to review this repository's pull requests")).toBeInTheDocument();
    expect(screen.queryByText(/There is no uncommitted work/)).not.toBeInTheDocument();
  });

  it("keeps its own empty state without one", async () => {
    const listChanges = vi.fn(async () => ({ ...CHANGES, default_id: null, changes: [] }));
    renderView(<ImpactView adapter={makeAdapter({ listChanges, analyzeChange: vi.fn() })} />);
    expect(await screen.findByText(/There is no uncommitted work/)).toBeInTheDocument();
  });

  it("keeps its own empty state when the host passes false", async () => {
    const listChanges = vi.fn(async () => ({ ...CHANGES, default_id: null, changes: [] }));
    renderView(<ImpactView adapter={makeAdapter({ listChanges, analyzeChange: vi.fn() })} emptyState={false} />);
    expect(await screen.findByText(/There is no uncommitted work/)).toBeInTheDocument();
  });
});

describe("the depth on screen", () => {
  it("stays the one of the result shown, in the selector and the Markdown link, while another is read", async () => {
    const analyzeChange = vi.fn(({ maxDepth }: { maxDepth: number }) =>
      maxDepth === 3 ? Promise.resolve({ ...changeResult(["src/a.ts"]), transitive_affected: [{ path: "src/app.ts", depth: 1, via: "src/a.ts" }] }) : new Promise<ChangeBlastRadiusResponse>(() => {}),
    );
    const adapter = makeAdapter({
      listChanges: vi.fn(async () => CHANGES),
      analyzeChange,
      changeMarkdownHref: ({ maxDepth }: { maxDepth: number }) => `/md?depth=${maxDepth}`,
    });
    renderView(<ImpactView adapter={adapter} />);
    const select = await screen.findByRole("combobox", { name: "Looks up to" });
    // jsdom has no scrolling, which the open list asks for.
    Element.prototype.scrollIntoView ??= () => {};
    fireEvent.keyDown(select, { key: "ArrowDown" });
    fireEvent.click(await screen.findByRole("option", { name: "1 import" }));
    expect(await screen.findByText("Reading up to 1 import...")).toBeInTheDocument();
    expect(select).toHaveTextContent("3 imports");
    await openMore();
    expect(await screen.findByRole("link", { name: /Markdown for agents/ })).toHaveAttribute("href", "/md?depth=3");
  });
});
