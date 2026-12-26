import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import type { NextAction, WorkspaceActionsResponse } from "@repowise-dev/types/actions";

import {
  WorkspaceNextActions,
  actionsCoverage,
  leadSteps,
} from "../../src/workspace/workspace-next-actions.js";

function action(id: string, title: string, tier: NextAction["tier"] = "plan"): NextAction {
  return {
    id,
    rule: "fragile_file",
    tier,
    horizons: ["week", "quarter"],
    severity: tier === "act_now" ? "critical" : "high",
    title,
    impact: "Changed 30 times in 90 days.",
    why: [],
    target: { kind: "file", path: "src/a.py", symbol: null },
    surface: "file",
    effort: "M",
    confidence: "high",
    value: 3,
    priority: 1.5,
    done_when: "Coverage reaches 80%.",
    command: null,
    marker: null,
    evidence_ids: [],
    evidence_total: 0,
    details: [],
    details_total: 0,
    commands: [],
    includes: [],
    fingerprint: "fp",
  };
}

function horizon(actions: NextAction[], total = actions.length) {
  return {
    actions,
    total,
    hidden: 0,
    by_tier: {
      act_now: actions.filter((a) => a.tier === "act_now").length,
      plan: total - actions.filter((a) => a.tier === "act_now").length,
    },
  };
}

const data: WorkspaceActionsResponse = {
  repos: [
    {
      alias: "backend",
      repo_id: "b1",
      status: "available",
      reason: "",
      horizons: { week: horizon([action("x", "Add tests around `poll.py`")], 3), quarter: horizon([]) },
    },
    {
      alias: "frontend",
      repo_id: "f1",
      status: "available",
      reason: "",
      horizons: {
        week: horizon([action("y", "Clean up `app.tsx`", "act_now")]),
        quarter: horizon([]),
      },
    },
    { alias: "docs", repo_id: null, status: "unavailable", reason: "Not indexed yet.", horizons: {} },
  ],
  cross_repo: [
    {
      kind: "breaking_contract",
      title: "Resolve 2 breaking contract changes",
      impact: "A provider changed a route another repository consumes.",
      count: 2,
      repos: ["frontend"],
    },
  ],
};

const props = {
  hrefFor: () => null,
  repoHref: (id: string, h: string) => `/repos/${id}/overview?horizon=${h}`,
  contractsHref: "/workspace/contracts",
};

/** The lines of the list, and one of them opened. */
const linesIn = (el: HTMLElement) => [...el.querySelectorAll<HTMLElement>("li > button[aria-expanded]")];
function openLines(el: HTMLElement, text: string) {
  linesIn(el).filter((b) => b.textContent!.startsWith(text)).forEach((b) => fireEvent.click(b));
}

describe("WorkspaceNextActions", () => {
  it("opens on three steps: cross-repo work, then each repository's lead, most urgent first", () => {
    const { container } = render(
      <WorkspaceNextActions data={data} {...props} hrefFor={(id, a) => `/repos/${id}/files/${a.id}`} />,
    );
    const steps = linesIn(container).map((b) => b.textContent);
    expect(steps).toEqual(["Resolve 2 breaking contract changes", "Clean up app.tsx", "Add tests around poll.py"]);
    // Each links to its evidence, and names its repository, which links to its own list.
    openLines(container, "Clean up");
    expect(screen.getByRole("link", { name: "Open details: Clean up app.tsx" })).toHaveAttribute("href", "/repos/f1/files/y");
    expect(screen.getByRole("link", { name: "backend" })).toHaveAttribute("href", "/repos/b1/overview?horizon=week");
  });

  it("keeps a place for a repository's step, and gives cross-repository work all three when there is none", () => {
    const cross_repo = ["one", "two", "three", "four"].map((kind) => ({ ...data.cross_repo[0]!, kind })) as typeof data.cross_repo;
    const keys = (repos: typeof data.repos) => leadSteps({ repos, cross_repo }, "week").map((s) => s.key);
    expect(keys(data.repos)).toEqual(["one", "two", "frontend:y"]);
    expect(keys([data.repos[2]!])).toEqual(["one", "two", "three"]);
  });

  it("gives a step every reason, and where it is", () => {
    const long = { ...action("z", "Split it"), impact: "It has many paths; easier to read; changed in 14 commits." };
    const repo = { ...data.repos[0]!, horizons: { week: horizon([long]), quarter: horizon([]) } };
    const { container } = render(<WorkspaceNextActions data={{ repos: [repo], cross_repo: [] }} {...props} />);
    expect(screen.queryByText(/It has many paths/)).toBeNull();
    openLines(container, "Split it");
    expect(screen.getByText("It has many paths; easier to read; changed in 14 commits.")).toBeInTheDocument();
    expect(screen.getByText("src/a.py")).toBeInTheDocument();
  });

  it("keeps the rest behind one disclosure, linking each repository's list on the same time frame", () => {
    const { container } = render(<WorkspaceNextActions data={data} {...props} />);
    const toggle = screen.getByRole("button", { name: "All next steps" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("link", { name: "All 3 in backend" })).toBeNull();

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("link", { name: "All 3 in backend" })).toHaveAttribute(
      "href",
      "/repos/b1/overview?horizon=week",
    );
    // Every row says which file, in the first steps and in the list.
    linesIn(container).forEach((b) => fireEvent.click(b));
    expect(screen.getAllByText("src/a.py")).toHaveLength(4);
    expect(screen.getByText(/Not included: docs \(not indexed yet\)/)).toBeInTheDocument();
  });

  it("offers the full list when a repository's only step did not fit, and says when steps are from the 90 days", () => {
    const repos = ["a", "b", "c", "d"].map((alias) => ({
      ...data.repos[0]!,
      alias,
      repo_id: alias,
      horizons: { week: horizon([]), quarter: horizon([action(alias, `Split ${alias}`)]) },
    }));
    const { rerender } = render(<WorkspaceNextActions data={{ repos, cross_repo: [] }} {...props} />);
    expect(screen.getByRole("button", { name: "All next steps" })).toBeInTheDocument();
    expect(screen.getByText("From the last 90 days of commits.")).toBeInTheDocument();
    rerender(<WorkspaceNextActions data={{ repos: repos.slice(0, 3), cross_repo: [] }} {...props} />);
    expect(screen.queryByRole("button", { name: "All next steps" })).toBeNull();
  });

  it("lists ten repositories of a large workspace, then the rest on request", () => {
    const repos = Array.from({ length: 12 }, (_, i) => ({ ...data.repos[0]!, alias: `svc-${i}`, repo_id: `s${i}` }));
    render(<WorkspaceNextActions data={{ repos, cross_repo: [] }} {...props} />);
    fireEvent.click(screen.getByRole("button", { name: "All next steps" }));
    expect(screen.getAllByRole("link", { name: /^All 3 in svc-/ })).toHaveLength(10);
    fireEvent.click(screen.getByRole("button", { name: "Show 2 more repositories" }));
    expect(screen.getAllByRole("link", { name: /^All 3 in svc-/ })).toHaveLength(12);
  });

  it("changes the full list's time frame without moving the first steps", () => {
    const { container } = render(<WorkspaceNextActions data={data} {...props} />);
    fireEvent.click(screen.getByRole("button", { name: "All next steps" }));
    // The time frames name their length: rolling windows, not calendar periods.
    fireEvent.click(screen.getByRole("radio", { name: /^90 days/ }));
    expect(screen.queryByRole("link", { name: "All 3 in backend" })).toBeNull();
    expect(container.querySelectorAll("ul")[0]!.querySelectorAll(":scope > li")).toHaveLength(3);
  });

  it("gives an opened line the agent prompt, loaded from that repository", async () => {
    const loadPrompt = vi.fn().mockResolvedValue("Row prompt");
    const { container } = render(<WorkspaceNextActions data={data} {...props} loadPrompt={loadPrompt} />);
    openLines(container, "Clean up");
    fireEvent.click(screen.getByRole("button", { name: /Copy prompt: Clean up/ }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("Row prompt")).toBeInTheDocument();
    expect(loadPrompt).toHaveBeenCalledWith("f1", expect.objectContaining({ id: "y" }), expect.any(String));
  });

  it("gives the full list's rows the same prompt and every reason, and calls no contract change 90 days of commits", () => {
    const long = { ...action("z", "Split it"), impact: "It has many paths; easier to read." };
    const repo = { ...data.repos[0]!, horizons: { week: horizon([long], 2), quarter: horizon([]) } };
    const { container, rerender } = render(
      <WorkspaceNextActions data={{ repos: [repo], cross_repo: [] }} {...props} loadPrompt={vi.fn()} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "All next steps" }));
    openLines(container, "Split it");
    expect(screen.getAllByText("It has many paths; easier to read.")).toHaveLength(2);
    expect(screen.getAllByRole("button", { name: /Copy prompt: Split it/ })).toHaveLength(2);
    rerender(<WorkspaceNextActions data={{ repos: [quiet("backend", "b1")], cross_repo: data.cross_repo }} {...props} />);
    expect(screen.queryByText("From the last 90 days of commits.")).toBeNull();
  });

  const quiet = (alias: string, id: string) => ({
    alias,
    repo_id: id,
    status: "available" as const,
    reason: "",
    horizons: { week: horizon([]), quarter: horizon([]) },
  });

  it("says nothing stands out only when every repository was checked", () => {
    render(
      <WorkspaceNextActions
        data={{ repos: [quiet("backend", "b1"), quiet("frontend", "f1")], cross_repo: [] }}
        {...props}
      />,
    );
    expect(screen.getByText(/^Nothing stands out in the 90-day time frame across 2 repositories\./)).toBeInTheDocument();
    expect(screen.getByText(/why nothing came up/)).toBeInTheDocument();
  });

  it("scopes a clean result to the repositories checked when one was not", () => {
    render(
      <WorkspaceNextActions
        data={{ repos: [quiet("backend", "b1"), data.repos[2]!], cross_repo: [] }}
        {...props}
      />,
    );
    expect(
      screen.getByText("Nothing stands out in the 90-day time frame in the 1 repository checked. 1 not checked."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/why nothing came up/)).toBeNull();
    expect(screen.getByText(/Not included: docs \(not indexed yet\)/)).toBeInTheDocument();
  });

  it("makes no claim about the code when no repository could be checked", () => {
    render(<WorkspaceNextActions data={{ repos: [data.repos[2]!], cross_repo: [] }} {...props} />);
    expect(screen.getByText(/No repository could be checked/)).toBeInTheDocument();
    expect(screen.queryByText(/Nothing stands out/)).toBeNull();
  });
});

describe("the link to a repository's full list", () => {
  it("promises a count only when the repository's Overview can list it", () => {
    const big = {
      ...data.repos[0]!,
      horizons: { week: horizon([action("x", "Add tests around `poll.py`")], 265), quarter: horizon([]) },
    };
    render(
      <WorkspaceNextActions
        data={{ repos: [big], cross_repo: [] }}
        hrefFor={() => null}
        repoHref={(id, h) => `/repos/${id}/overview?horizon=${h}`}
        contractsHref="/workspace/contracts"
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "All next steps" }));
    expect(screen.queryByText(/All 265/)).toBeNull();
    expect(screen.getByRole("link", { name: "Open Do next in backend" })).toBeInTheDocument();
  });
});

describe("actionsCoverage", () => {
  it("counts the repositories checked and lists the ones that were not", () => {
    const { checked, notChecked } = actionsCoverage(data);
    expect(checked).toBe(2);
    expect(notChecked.map((r) => r.alias)).toEqual(["docs"]);
  });
});
