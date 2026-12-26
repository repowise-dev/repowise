// @vitest-environment jsdom

import { readFileSync } from "node:fs";
import path from "node:path";
import { SWRConfig } from "swr";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { doneFixture, stepFixture, stepsFixture } from "./setup-fixture";

const mocks = vi.hoisted(() => ({ getRepoSetup: vi.fn(), identity: null as unknown, coverageProps: vi.fn() }));

vi.mock("@/lib/api/setup", () => ({ getRepoSetup: mocks.getRepoSetup }));
vi.mock("@/lib/hooks/use-repo", () => ({ useRepo: () => ({ repo: { name: "acme" } }) }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@repowise-dev/ui/health", () => ({
  CoverageView: (props: unknown) => {
    mocks.coverageProps(props);
    return <p>coverage view</p>;
  },
}));
vi.mock("@/lib/hooks/use-hosted-identity", () => ({ useHostedIdentity: () => ({ identity: mocks.identity }) }));

import { PageStepBand, usePageStepBand } from "./page-step";
import { TestsView } from "@/components/tests/tests-view";

const coverage = stepFixture("coverage_missing", {
  title: "Add a test coverage report",
  impact: "Without one, Repowise cannot tell tested code from untested code.",
  payoff: "Add a coverage report to see what is tested, not guessed.",
  command: "repowise coverage setup",
  view: "repo.tests",
  rung: 4,
} as never);

/** A page with its own ask for the docs model step, as the docs landing has. */
function OwnAsk() {
  const step = usePageStepBand({ repoId: "r1", view: "repo.docs", nudges: ["docs"], ownAsk: true });
  return (
    <>
      {step.element}
      {step.ownAskUp && <p>own ask</p>}
      {step.tipLink && <a href={step.tipLink.href}>{step.tipLink.label}</a>}
    </>
  );
}

function withSetup(node: React.ReactNode, steps = [coverage]) {
  mocks.getRepoSetup.mockResolvedValue(doneFixture({ setup: stepsFixture(steps) }));
  return render(<SWRConfig value={{ provider: () => new Map() }}>{node}</SWRConfig>);
}

beforeEach(() => {
  window.localStorage.clear();
  mocks.identity = null;
});
afterEach(() => vi.clearAllMocks());

describe("PageStepBand", () => {
  it("shows the open coverage step on Tests, with the shared prompt label", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    withSetup(<PageStepBand repoId="r1" view="repo.tests" />);
    expect(await screen.findByRole("region", { name: "Add a test coverage report" })).toBeTruthy();
    expect(screen.getByText("Add a coverage report to see what is tested, not guessed.")).toBeTruthy();
    expect(screen.queryByText(coverage.impact)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Copy prompt for your agent" }));
    const prompt = writeText.mock.calls[0]![0] as string;
    expect(prompt).toContain("repowise reports for acme: Add a test coverage report.");
    expect(prompt).toContain("`repowise coverage setup`");
    // The full account rides in the prompt, not the band.
    expect(prompt).toContain(coverage.impact);
  });

  it("shows issue history's plugin step on Commits, hidden apart from Production's", async () => {
    const forge = stepFixture("plugin_suggested", {
      title: "Connect GitHub or GitLab issues",
      payoff: "Connect issues so commits tied to a bug count as fixes in change risk.",
      command: "repowise sources sync --source forge",
      view: "repo.commits",
      plugin: "forge",
      rung: 5,
    } as never);
    withSetup(<PageStepBand repoId="r1" view="repo.commits" />, [forge]);
    expect(await screen.findByRole("region", { name: "Connect GitHub or GitLab issues" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Hide this step" }));
    expect(window.localStorage.getItem("repowise.step.r1.plugin_suggested.repo.commits")).toBe("1");
    expect(window.localStorage.getItem("repowise.step.r1.plugin_suggested")).toBeNull();
    expect(screen.getByRole("button", { name: "Issue history step hidden. Show" })).toBeTruthy();
  });

  it("leaves a chip after dismissal that brings the step back, per repo", async () => {
    withSetup(<PageStepBand repoId="r1" view="repo.tests" />);
    fireEvent.click(await screen.findByRole("button", { name: "Hide this step" }));
    expect(screen.queryByRole("region")).toBeNull();
    expect(window.localStorage.getItem("repowise.step.r1.coverage_missing")).toBe("1");
    fireEvent.click(screen.getByRole("button", { name: "Coverage step hidden. Show" }));
    expect(screen.getByRole("region", { name: "Add a test coverage report" })).toBeTruthy();
  });

  it("hands the tip to the page's own ask while no step is open, and the band takes over once one is", async () => {
    mocks.identity = { signed_in: false, hints_enabled: true };
    withSetup(<OwnAsk />, []);
    expect(await screen.findByText("own ask")).toBeTruthy();
    const link = await screen.findByRole("link", { name: "Or use repowise.dev, model included" });
    expect(link.getAttribute("href")).toContain("src=local_web_docs");
    // One tip per page: no banner beside the page's ask.
    expect(screen.queryByText(/Want AI-written docs/)).toBeNull();
    cleanup();
    const model = stepFixture("docs_model_ready", { title: "Write the docs with a model", view: "repo.docs" } as never);
    withSetup(<OwnAsk />, [model]);
    expect(await screen.findByRole("region", { name: "Write the docs with a model" })).toBeTruthy();
    expect(screen.queryByText("own ask")).toBeNull();
  });

  it("shows the docs model step on Documentation", async () => {
    const model = stepFixture("docs_model_ready", { title: "Write the docs with a model", view: "repo.docs" } as never);
    withSetup(<PageStepBand repoId="r1" view="repo.docs" />, [model]);
    expect(await screen.findByRole("region", { name: "Write the docs with a model" })).toBeTruthy();
  });

  it("folds the page's hosted tip into the band as a quiet link", async () => {
    mocks.identity = { signed_in: false, hints_enabled: true };
    const model = stepFixture("docs_model_ready", { title: "Write the docs with a model", view: "repo.docs" } as never);
    withSetup(<PageStepBand repoId="r1" view="repo.docs" nudges={["docs"]} />, [model]);
    const link = await screen.findByRole("link", { name: "Or use repowise.dev, model included" });
    expect(link.getAttribute("href")).toContain("src=local_web_docs");
    // One tip per page: no banner beside the band.
    expect(screen.queryByText(/Want AI-written docs/)).toBeNull();
  });

  it("copies a plugin step's whole ordered list, leaving the secret to the person", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    const postgres = stepFixture("plugin_suggested", {
      plugin: "postgres",
      title: "Connect Postgres",
      view: "repo.production",
      command: "repowise config set-secret REPOWISE_PLUGIN_POSTGRES_URL",
      commands: [
        { purpose: "Secret", mcp: null, cli: "repowise config set-secret REPOWISE_PLUGIN_POSTGRES_URL" },
        { purpose: "First sync", mcp: null, cli: "repowise sources sync --source postgres" },
      ],
    } as never);
    withSetup(<PageStepBand repoId="r1" view="repo.production" />, [postgres]);
    fireEvent.click(await screen.findByRole("button", { name: "Copy prompt for your agent" }));
    const prompt = writeText.mock.calls[0]![0] as string;
    expect(prompt).toContain("repowise sources sync --source postgres");
    expect(prompt).toContain("I set REPOWISE_PLUGIN_POSTGRES_URL myself");
    expect(prompt).not.toContain("`repowise config set-secret");
  });

  it("puts the page's own action for the step into the band", async () => {
    const write = vi.fn();
    const model = stepFixture("docs_model_ready", { title: "Write the docs with a model", view: "repo.docs" } as never);
    withSetup(
      <PageStepBand
        repoId="r1"
        view="repo.docs"
        actions={{ docs_model_ready: { label: "Write 3 pages with AI", onClick: write } }}
      />,
      [model],
    );
    fireEvent.click(await screen.findByRole("button", { name: "Write 3 pages with AI" }));
    expect(write).toHaveBeenCalledOnce();
  });

  it("keeps the tip's own banner when no step band shows", async () => {
    mocks.identity = { signed_in: false, hints_enabled: true };
    withSetup(<PageStepBand repoId="r1" view="repo.docs" nudges={["docs"]} />);
    expect(await screen.findByText(/Want AI-written docs/)).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Or use repowise.dev, model included" })).toBeNull();
  });

  it("leaves the tip out of the band once this browser dismissed it", async () => {
    mocks.identity = { signed_in: false, hints_enabled: true };
    window.localStorage.setItem("repowise:hosted-nudge-dismissed:docs", "1");
    const model = stepFixture("docs_model_ready", { title: "Write the docs with a model", view: "repo.docs" } as never);
    withSetup(<PageStepBand repoId="r1" view="repo.docs" nudges={["docs"]} />, [model]);
    expect(await screen.findByRole("region", { name: "Write the docs with a model" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Or use repowise.dev, model included" })).toBeNull();
  });

  it("gives the tip its banner back once the band is hidden to its chip", async () => {
    mocks.identity = { signed_in: false, hints_enabled: true };
    const model = stepFixture("docs_model_ready", { title: "Write the docs with a model", view: "repo.docs" } as never);
    withSetup(<PageStepBand repoId="r1" view="repo.docs" nudges={["docs"]} />, [model]);
    fireEvent.click(await screen.findByRole("button", { name: "Hide this step" }));
    expect(await screen.findByText(/Want AI-written docs/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Documentation step hidden. Show" })).toBeTruthy();
  });

  it("shows nothing on a page no open step is for", async () => {
    withSetup(<PageStepBand repoId="r1" view="repo.docs" />);
    await vi.waitFor(() => expect(mocks.getRepoSetup).toHaveBeenCalled());
    expect(screen.queryByRole("region")).toBeNull();
  });
});

describe("page wiring", () => {
  it("puts the coverage step above the Tests view", async () => {
    withSetup(<TestsView repoId="r1" />);
    const band = await screen.findByRole("region", { name: "Add a test coverage report" });
    const view = screen.getByText("coverage view");
    expect(band.compareDocumentPosition(view) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // The view does not ask for a report a second time.
    await vi.waitFor(() =>
      expect(mocks.coverageProps).toHaveBeenLastCalledWith(expect.objectContaining({ setupStepShown: true })),
    );
    // Hidden to its chip, the band no longer asks, so the view does again.
    fireEvent.click(screen.getByRole("button", { name: "Hide this step" }));
    expect(mocks.coverageProps).toHaveBeenLastCalledWith(expect.objectContaining({ setupStepShown: false }));
  });

  it("lets the Tests view ask for a report when no coverage step is open", async () => {
    withSetup(<TestsView repoId="r1" />, []);
    await vi.waitFor(() =>
      expect(mocks.coverageProps).toHaveBeenLastCalledWith(expect.objectContaining({ setupStepShown: false })),
    );
  });

  it("mounts the docs step in the reading column, carrying the page's tip", () => {
    const source = readFileSync(
      path.resolve(__dirname, "../docs/docs-explorer.tsx"),
      "utf8",
    );
    expect(source).toMatch(/usePageStepBand\(\{\s*repoId,\s*view: "repo\.docs"/);
    expect(source).toContain('nudges: [hasStubs && "docs"]');
    expect(source).toContain("topSlot={docsStep.element}");
    // The tree's and the menu's write action step aside only while the band is up.
    expect(source).toContain('docsStep.shown && docsStep.step?.rule === "docs_model_ready"');
    // One ask for the write action: the band, else the landing's notice, else the tree and the menu.
    expect(source).toContain("const writeCount = writeAsked ? 0 : stubCount;");
    expect(source).toContain("ownAsk: modelAskApplies");
    expect(source).toContain("link={docsStep.tipLink}");
    expect(source).toContain("actions: modelStepActions(");
    expect(source).not.toContain("<HostedNudgeSlot");
  });
});
