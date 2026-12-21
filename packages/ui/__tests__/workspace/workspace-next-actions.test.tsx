import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import type { NextAction, WorkspaceActionsResponse } from "@repowise-dev/types/actions";

import {
  WorkspaceNextActions,
  actionsCoverage,
} from "../../src/workspace/workspace-next-actions.js";

/** The section starts folded; open it to read its rows. */
function openSection() {
  fireEvent.click(within(screen.getByRole("heading", { level: 2 })).getByRole("button"));
}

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

describe("WorkspaceNextActions", () => {
  it("leads with cross-repo work, then the repository with work to do now", () => {
    render(
      <WorkspaceNextActions
        data={data}
        hrefFor={() => null}
        repoHref={(id, h) => `/repos/${id}/overview?horizon=${h}`}
        contractsHref="/workspace/contracts"
      />,
    );
    openSection();
    const headings = screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent);
    expect(headings).toEqual(["Across repositories", "frontend", "backend"]);
    // The full list opens on the time frame shown here.
    expect(screen.getByRole("link", { name: "All 3 in backend" })).toHaveAttribute(
      "href",
      "/repos/b1/overview?horizon=week",
    );
    expect(screen.getByText(/Not included: docs \(not indexed yet\)/)).toBeInTheDocument();
    expect(screen.getByText(/5 things worth doing this week/)).toBeInTheDocument();
  });

  it("loads an opened action's prompt from its own repository", async () => {
    const loadPrompt = vi.fn().mockResolvedValue("Prompt from core");
    render(
      <WorkspaceNextActions
        data={data}
        hrefFor={() => null}
        repoHref={(id, h) => `/repos/${id}/overview?horizon=${h}`}
        contractsHref="/workspace/contracts"
        loadPrompt={loadPrompt}
      />,
    );
    openSection();
    fireEvent.click(screen.getByRole("listitem", { name: /Open Clean up/ }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("Prompt from core")).toBeInTheDocument();
    expect(loadPrompt).toHaveBeenCalledWith("f1", expect.objectContaining({ id: "y" }), expect.any(String));
  });

  it("gives each repository's rows the agent prompt, loaded from that repository", async () => {
    const loadPrompt = vi.fn().mockResolvedValue("Row prompt");
    render(
      <WorkspaceNextActions
        data={data}
        hrefFor={() => null}
        repoHref={(id, h) => `/repos/${id}/overview?horizon=${h}`}
        contractsHref="/workspace/contracts"
        loadPrompt={loadPrompt}
      />,
    );
    openSection();
    fireEvent.click(screen.getByRole("button", { name: /Copy prompt: Clean up/ }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("Row prompt")).toBeInTheDocument();
    expect(loadPrompt).toHaveBeenCalledWith("f1", expect.objectContaining({ id: "y" }), expect.any(String));
  });
  it("is folded by default, with the count and the lead item on its heading", () => {
    const { container } = render(
      <WorkspaceNextActions
        data={data}
        hrefFor={() => null}
        repoHref={(id, h) => `/repos/${id}/overview?horizon=${h}`}
        contractsHref="/workspace/contracts"
      />,
    );
    const heading = screen.getByRole("heading", { level: 2 });
    expect(within(heading).getByRole("button")).toHaveAttribute("aria-expanded", "false");
    // The count and the lead item sit beside the heading, outside its name.
    const summary = heading.parentElement!;
    expect(summary).toHaveTextContent("Do next");
    // Cross-repo work leads the open list, so it leads the folded heading too.
    expect(summary).toHaveTextContent(
      "5 things this week · top: Resolve 2 breaking contract changes across repositories",
    );
  });

  it("names the lead repository action when there is no cross-repo work", () => {
    const { container } = render(
      <WorkspaceNextActions
        data={{ ...data, cross_repo: [] }}
        hrefFor={() => null}
        repoHref={(id, h) => `/repos/${id}/overview?horizon=${h}`}
        contractsHref="/workspace/contracts"
      />,
    );
    expect(screen.getByRole("heading", { level: 2 }).parentElement).toHaveTextContent(
      "4 things this week · top: Clean up app.tsx in frontend",
    );
  });

  const quiet = (alias: string, id: string) => ({
    alias,
    repo_id: id,
    status: "available" as const,
    reason: "",
    horizons: { week: horizon([]), quarter: horizon([]) },
  });
  const render_ = (d: WorkspaceActionsResponse) =>
    render(
      <WorkspaceNextActions
        data={d}
        hrefFor={() => null}
        repoHref={(id, h) => `/repos/${id}/overview?horizon=${h}`}
        contractsHref="/workspace/contracts"
      />,
    );

  it("says nothing stands out only when every repository was checked", () => {
    const { container } = render_({
      repos: [quiet("backend", "b1"), quiet("frontend", "f1")],
      cross_repo: [],
    });
    expect(screen.getByRole("heading", { level: 2 }).parentElement).toHaveTextContent("Nothing stands out this quarter");
    expect(screen.getByText("Nothing stands out this quarter in 2 repositories.")).toBeInTheDocument();
  });

  it("scopes a clean result to the repositories checked when one was not", () => {
    const { container } = render_({ repos: [quiet("backend", "b1"), data.repos[2]!], cross_repo: [] });
    const summary = screen.getByRole("heading", { level: 2 }).parentElement!;
    expect(summary).toHaveTextContent("1 of 2 repositories checked");
    expect(summary).not.toHaveTextContent("Nothing stands out");
    expect(
      screen.getByText("Nothing stands out this quarter in the 1 repository checked. 1 not checked."),
    ).toBeInTheDocument();
    expect(screen.getByText(/Not included: docs \(not indexed yet\)/)).toBeInTheDocument();
  });

  it("makes no claim about the code when no repository could be checked", () => {
    const { container } = render_({ repos: [data.repos[2]!], cross_repo: [] });
    expect(screen.getByRole("heading", { level: 2 }).parentElement).toHaveTextContent("No repository checked");
    expect(screen.queryByText(/Nothing stands out/)).toBeNull();
    expect(screen.queryByText(/why nothing came up/)).toBeNull();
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
