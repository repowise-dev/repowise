// @vitest-environment jsdom

import { readFileSync } from "node:fs";
import path from "node:path";
import { SWRConfig } from "swr";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { doneFixture, stepFixture, stepsFixture } from "./setup-fixture";

const mocks = vi.hoisted(() => ({ getRepoSetup: vi.fn() }));

vi.mock("@/lib/api/setup", () => ({ getRepoSetup: mocks.getRepoSetup }));
vi.mock("@/lib/hooks/use-repo", () => ({ useRepo: () => ({ repo: { name: "acme" } }) }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@repowise-dev/ui/health", () => ({ CoverageView: () => <p>coverage view</p> }));

import { PageStepBand } from "./page-step";
import { TestsView } from "@/components/tests/tests-view";

const coverage = stepFixture("coverage_missing", {
  title: "Add a test coverage report",
  impact: "Tested and untested code read as measured.",
  command: "repowise coverage setup",
  view: "repo.tests",
  rung: 4,
} as never);

function withSetup(node: React.ReactNode, steps = [coverage]) {
  mocks.getRepoSetup.mockResolvedValue(doneFixture({ setup: stepsFixture(steps) }));
  return render(<SWRConfig value={{ provider: () => new Map() }}>{node}</SWRConfig>);
}

beforeEach(() => window.localStorage.clear());
afterEach(() => vi.clearAllMocks());

describe("PageStepBand", () => {
  it("shows the open coverage step on Tests, with the shared prompt label", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    withSetup(<PageStepBand repoId="r1" view="repo.tests" />);
    expect(await screen.findByRole("region", { name: "Add a test coverage report" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Copy prompt for your agent" }));
    const prompt = writeText.mock.calls[0]![0] as string;
    expect(prompt).toContain("repowise reports for acme: Add a test coverage report.");
    expect(prompt).toContain("`repowise coverage setup`");
  });

  it("leaves a chip after dismissal that brings the step back, per repo", async () => {
    withSetup(<PageStepBand repoId="r1" view="repo.tests" />);
    fireEvent.click(await screen.findByRole("button", { name: "Hide this step" }));
    expect(screen.queryByRole("region")).toBeNull();
    expect(window.localStorage.getItem("repowise.step.r1.coverage_missing")).toBe("1");
    fireEvent.click(screen.getByRole("button", { name: "Coverage step hidden. Show" }));
    expect(screen.getByRole("region", { name: "Add a test coverage report" })).toBeTruthy();
  });

  it("leaves out a step the page already asks for in its own words", async () => {
    const model = stepFixture("docs_model_ready", { title: "Write the docs with a model", view: "repo.docs" } as never);
    withSetup(<PageStepBand repoId="r1" view="repo.docs" skip={["docs_model_ready"]} />, [model]);
    await vi.waitFor(() => expect(mocks.getRepoSetup).toHaveBeenCalled());
    expect(screen.queryByRole("region")).toBeNull();
  });

  it("shows the docs model step on Documentation", async () => {
    const model = stepFixture("docs_model_ready", { title: "Write the docs with a model", view: "repo.docs" } as never);
    withSetup(<PageStepBand repoId="r1" view="repo.docs" />, [model]);
    expect(await screen.findByRole("region", { name: "Write the docs with a model" })).toBeTruthy();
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
  });

  it("mounts the docs step under the Documentation bar", () => {
    const source = readFileSync(
      path.resolve(__dirname, "../docs/docs-explorer.tsx"),
      "utf8",
    );
    expect(source).toMatch(/<PageStepBand\s+repoId=\{repoId\}\s+view="repo\.docs"/);
  });
});
