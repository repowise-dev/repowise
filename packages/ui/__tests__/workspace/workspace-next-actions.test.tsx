import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import type { NextAction, WorkspaceActionsResponse } from "@repowise-dev/types/actions";

import {
  WorkspaceNextActions,
  actionsCoverage,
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

describe("WorkspaceNextActions", () => {
  it("opens on three rows: cross-repo work, then each repository's lead, most urgent first", () => {
    const { container } = render(<WorkspaceNextActions data={data} {...props} />);
    const preview = container.querySelector("ul")!;
    const text = preview.textContent!;
    expect(text.indexOf("Across repositories")).toBeLessThan(text.indexOf("frontend"));
    expect(text.indexOf("frontend")).toBeLessThan(text.indexOf("backend"));
    expect(preview.querySelectorAll(":scope > li")).toHaveLength(3);
    // Says how the three were picked, and counts with units.
    expect(screen.getByText(/^Cross-repository work first/)).toBeInTheDocument();
    expect(
      screen.getByText("5 recommended actions from the last 7 days of commits across 2 repositories."),
    ).toBeInTheDocument();
  });

  it("keeps the rest behind one disclosure, linking each repository's list on the same time frame", () => {
    render(<WorkspaceNextActions data={data} {...props} />);
    const toggle = screen.getByRole("button", { name: "More, by repository" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("link", { name: "All 3 in backend" })).toBeNull();

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const headings = screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent);
    expect(headings).toEqual(["Across repositories", "frontend", "backend"]);
    expect(screen.getByRole("link", { name: "All 3 in backend" })).toHaveAttribute(
      "href",
      "/repos/b1/overview?horizon=week",
    );
    expect(screen.getByText(/Not included: docs \(not indexed yet\)/)).toBeInTheDocument();
  });

  it("starts a new time frame on its three rows, never leaving an open list without its toggle", () => {
    render(<WorkspaceNextActions data={data} {...props} />);
    fireEvent.click(screen.getByRole("button", { name: "More, by repository" }));
    // The time frames name their length: rolling windows, not calendar periods.
    expect(screen.getByRole("radio", { name: /^7 days/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: /^90 days/ }));
    expect(screen.queryByRole("heading", { level: 3 })).toBeNull();
  });

  it("loads an opened action's prompt from its own repository", async () => {
    const loadPrompt = vi.fn().mockResolvedValue("Prompt from core");
    render(<WorkspaceNextActions data={data} {...props} loadPrompt={loadPrompt} />);
    fireEvent.click(screen.getByRole("listitem", { name: /Open Clean up/ }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("Prompt from core")).toBeInTheDocument();
    expect(loadPrompt).toHaveBeenCalledWith("f1", expect.objectContaining({ id: "y" }), expect.any(String));
  });

  it("gives each opening row the agent prompt, loaded from that repository", async () => {
    const loadPrompt = vi.fn().mockResolvedValue("Row prompt");
    render(<WorkspaceNextActions data={data} {...props} loadPrompt={loadPrompt} />);
    fireEvent.click(screen.getByRole("button", { name: /Copy prompt: Clean up/ }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("Row prompt")).toBeInTheDocument();
    expect(loadPrompt).toHaveBeenCalledWith("f1", expect.objectContaining({ id: "y" }), expect.any(String));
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
    expect(screen.getByText("Nothing stands out in the last 90 days of commits across 2 repositories.")).toBeInTheDocument();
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
      screen.getByText("Nothing stands out in the last 90 days of commits in the 1 repository checked. 1 not checked."),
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
    fireEvent.click(screen.getByRole("button", { name: "More, by repository" }));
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
