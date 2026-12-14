import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useState } from "react";
import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import type { NextAction } from "@repowise-dev/types/generated/http";

import {
  StepBand,
  StepEmpty,
  stepsForView,
  useStepDismissal,
  type StepLabels,
  type StepRow,
} from "../../src/setup/step-states";

const action = (over: Partial<NextAction>): NextAction =>
  ({
    id: over.rule ?? "x",
    rule: "coverage_missing",
    tier: "improve_signal",
    title: "Add a test coverage report",
    impact: "Without one, Repowise cannot tell tested code from untested code.",
    payoff: "Add a coverage report to see what is tested, not guessed.",
    command: "repowise coverage setup",
    view: "repo.tests",
    rung: 4,
    ...over,
  }) as NextAction;

const LABELS: StepLabels = {
  copyPrompt: "Copy prompt for your agent",
  copied: "Copied",
  showCommand: "Show command",
  hideCommand: "Hide command",
  dismiss: "Hide this step",
  restore: (title) => `${title} hidden. Show`,
  refresh: "Refresh",
};

const open: StepRow = stepsForView([action({})], "repo.tests")[0]!;

describe("stepsForView", () => {
  it("keeps setup rows for the view, in served order, with backticks stripped", () => {
    const rows = stepsForView(
      [
        action({ rule: "coverage_found", title: "Add the coverage report at `lcov.info`" }),
        action({ rule: "docs_model_ready", view: "repo.docs" }),
        action({ rule: "fragile_file", tier: "plan", view: "repo.tests" }),
        action({ rule: "coverage_stale", title: "Refresh the test coverage report" }),
      ],
      "repo.tests",
    );
    expect(rows.map((r) => [r.rule, r.state])).toEqual([
      ["coverage_found", "open"],
      ["coverage_stale", "stale"],
    ]);
    expect(rows[0]!.title).toBe("Add the coverage report at lcov.info");
    expect(rows[0]!.rung).toBe(4);
    expect(rows[0]!.payoff).toBe("Add a coverage report to see what is tested, not guessed.");
  });

  it("falls back to the title when a server serves no payoff", () => {
    const [row] = stepsForView([action({ payoff: null, title: "Add `lcov.info`" })], "repo.tests");
    expect(row!.payoff).toBe("Add lcov.info.");
  });

  it("is empty without rows or for a row no page carries", () => {
    expect(stepsForView(undefined, "repo.tests")).toEqual([]);
    expect(stepsForView([action({ view: null })], "repo.tests")).toEqual([]);
  });
});

describe("StepBand", () => {
  it("says the short payoff only, and reveals the full account with the command", () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    const onCopy = vi.fn();
    render(
      <StepBand
        step={open}
        prompt={() => "the prompt"}
        labels={LABELS}
        dismissed={false}
        onDismiss={() => {}}
        onRestore={() => {}}
        onCopyPrompt={onCopy}
      />,
    );
    expect(screen.getByRole("region", { name: open.title })).toHaveAttribute("data-state", "open");
    expect(screen.getByText(open.payoff)).toBeInTheDocument();
    expect(screen.queryByText(open.impact)).toBeNull();
    expect(screen.queryByText(open.title)).toBeNull();
    expect(screen.queryByText("repowise coverage setup")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show command" }));
    expect(screen.getByText("repowise coverage setup")).toBeInTheDocument();
    expect(screen.getByText(open.impact)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Hide command" }));
    expect(screen.queryByText("repowise coverage setup")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Copy prompt for your agent" }));
    expect(writeText).toHaveBeenCalledWith("the prompt");
    expect(onCopy).toHaveBeenCalledOnce();
  });

  it("folds to a chip when dismissed, and the chip restores it", () => {
    const onDismiss = vi.fn();
    const onRestore = vi.fn();
    const { rerender } = render(
      <StepBand step={open} prompt={() => ""} labels={LABELS} dismissed={false} onDismiss={onDismiss} onRestore={onRestore} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Hide this step" }));
    expect(onDismiss).toHaveBeenCalledOnce();
    rerender(
      <StepBand step={open} prompt={() => ""} labels={LABELS} dismissed onDismiss={onDismiss} onRestore={onRestore} />,
    );
    expect(screen.queryByRole("region")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: `${open.title} hidden. Show` }));
    expect(onRestore).toHaveBeenCalledOnce();
  });

  it("reads stale in the warning tone, with the command open as the refresh", () => {
    const stale = { ...open, rule: "coverage_stale", state: "stale" as const };
    render(
      <StepBand step={stale} prompt={() => ""} labels={LABELS} dismissed={false} onDismiss={() => {}} onRestore={() => {}} />,
    );
    const band = screen.getByRole("region", { name: stale.title });
    expect(band).toHaveAttribute("data-state", "stale");
    expect(band.className).toContain("border-[var(--color-warning)]");
    expect(screen.getByText("repowise coverage setup")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Hide command" }));
    expect(screen.getByRole("button", { name: "Show command" })).toBeInTheDocument();
  });

  it("starts fresh when the step turns stale in place", () => {
    const props = { prompt: () => "", labels: LABELS, dismissed: false, onDismiss: () => {}, onRestore: () => {} };
    const { rerender } = render(<StepBand step={open} {...props} />);
    expect(screen.queryByText("repowise coverage setup")).toBeNull();
    rerender(<StepBand step={{ ...open, rule: "coverage_stale", state: "stale" }} {...props} />);
    expect(screen.getByText("repowise coverage setup")).toBeInTheDocument();
  });

  it("moves focus to the chip on hide and back to the band on restore", () => {
    function Host() {
      const [dismissed, setDismissed] = useState(false);
      return (
        <StepBand
          step={open}
          prompt={() => ""}
          labels={LABELS}
          dismissed={dismissed}
          onDismiss={() => setDismissed(true)}
          onRestore={() => setDismissed(false)}
        />
      );
    }
    render(<Host />);
    fireEvent.click(screen.getByRole("button", { name: "Hide this step" }));
    expect(document.activeElement).toBe(screen.getByRole("button", { name: `${open.title} hidden. Show` }));
    fireEvent.click(screen.getByRole("button", { name: `${open.title} hidden. Show` }));
    expect(document.activeElement).toBe(screen.getByRole("region", { name: open.title }));
  });

  it("calls onRefresh when the host can refresh a stale step itself", () => {
    const onRefresh = vi.fn();
    const stale = { ...open, state: "stale" as const };
    render(
      <StepBand step={stale} prompt={() => ""} labels={LABELS} dismissed={false} onDismiss={() => {}} onRestore={() => {}} onRefresh={onRefresh} />,
    );
    expect(screen.queryByText("repowise coverage setup")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(onRefresh).toHaveBeenCalledOnce();
  });
});

describe("StepBand action", () => {
  it("carries the host's in-place action, disabled while it runs", () => {
    const onClick = vi.fn();
    const props = { step: open, prompt: () => "", labels: LABELS, dismissed: false, onDismiss: () => {}, onRestore: () => {} };
    const { rerender } = render(<StepBand {...props} action={{ label: "Write 12 pages with AI", onClick }} />);
    fireEvent.click(screen.getByRole("button", { name: "Write 12 pages with AI" }));
    expect(onClick).toHaveBeenCalledOnce();
    rerender(<StepBand {...props} action={{ label: "Write 12 pages with AI", onClick, disabled: true }} />);
    expect(screen.getByRole("button", { name: "Write 12 pages with AI" })).toBeDisabled();
  });
});

describe("StepBand secondary link", () => {
  it("ends the band with the host's quiet link", () => {
    const onClick = vi.fn();
    render(
      <StepBand
        step={open}
        prompt={() => ""}
        labels={LABELS}
        dismissed={false}
        onDismiss={() => {}}
        onRestore={() => {}}
        secondary={{ label: "Or use repowise.dev, model included", href: "https://repowise.dev/hosted", onClick }}
      />,
    );
    const link = screen.getByRole("link", { name: "Or use repowise.dev, model included" });
    expect(link).toHaveAttribute("href", "https://repowise.dev/hosted");
    expect(link).toHaveAttribute("target", "_blank");
    fireEvent.click(link);
    expect(onClick).toHaveBeenCalledOnce();
  });
});

describe("StepEmpty", () => {
  it("puts the preview beside the step, the prompt first, then the command and the verify line", () => {
    render(
      <StepEmpty
        step={open}
        prompt={() => ""}
        labels={{ ...LABELS, previewHeading: "Once connected", stepHeading: "One step", verify: "Check with" }}
        preview={<p>Ranked functions</p>}
        verifyCommand="repowise status"
      />,
    );
    expect(screen.getByRole("heading", { name: "Once connected" })).toBeInTheDocument();
    expect(screen.getByText("Ranked functions")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "One step" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copy prompt for your agent" })).toBeInTheDocument();
    expect(screen.getByText("repowise coverage setup")).toBeInTheDocument();
    expect(screen.getByText("repowise status")).toBeInTheDocument();
  });

  it("lists further steps under the first, each with its own prompt, and the footer once", async () => {
    const sentry: StepRow = { ...open, rule: "plugin_suggested", title: "Connect Sentry", command: "repowise plugins add sentry" };
    const postgres: StepRow = { ...open, rule: "plugin_suggested", title: "Connect PostgreSQL", payoff: "Each function shows its database time.", command: "repowise plugins add postgres" };
    render(
      <StepEmpty
        step={sentry}
        prompt={() => "sentry"}
        mark={<span>S</span>}
        verifyCommand="repowise sources sync --source sentry"
        more={[{ step: postgres, prompt: () => "postgres", mark: <span>P</span> }]}
        labels={{ ...LABELS, previewHeading: "Known now", stepHeading: "What connecting adds", verify: "Check with" }}
        preview={<p>Figures</p>}
        footer={<p>One tip</p>}
      />,
    );
    expect(screen.getByRole("region", { name: "What connecting adds" })).toBeInTheDocument();
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
    expect(screen.getByRole("button", { name: "Copy prompt for your agent: Connect Sentry" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copy prompt for your agent: Connect PostgreSQL" })).toBeInTheDocument();
    expect(screen.getByText("repowise plugins add postgres")).toBeInTheDocument();
    expect(screen.getByText("repowise sources sync --source sentry")).toBeInTheDocument();
    expect(screen.getAllByText("One tip")).toHaveLength(1);
    expect(screen.getByText(postgres.payoff)).toBeInTheDocument();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    fireEvent.click(screen.getByRole("button", { name: "Copy prompt for your agent: Connect PostgreSQL" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("postgres"));
  });
});

describe("a command with a placeholder", () => {
  const sentry: StepRow = { ...open, rule: "plugin_suggested", title: "Connect Sentry", command: "repowise config set plugins.sentry.org '<value>'" };
  const labels = { ...LABELS, fillNote: "Replace <value> with your own.", previewHeading: "Known now", stepHeading: "Adds", verify: "Check with" };

  it("waits behind Show command on a card, with the note, so the prompt leads", () => {
    render(<StepEmpty step={sentry} prompt={() => ""} labels={labels} preview={null} verifyCommand="repowise sources sync --source sentry" />);
    expect(screen.queryByText(sentry.command!)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show command" }));
    expect(screen.getByText("Replace <value> with your own.")).toBeInTheDocument();
    expect(screen.getByText(sentry.command!)).toBeInTheDocument();
    expect(screen.getByText("repowise sources sync --source sentry")).toBeInTheDocument();
  });

  it("carries the note in the band's revealed command", () => {
    render(<StepBand step={sentry} prompt={() => ""} labels={labels} dismissed={false} onDismiss={() => {}} onRestore={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Show command" }));
    expect(screen.getByText("Replace <value> with your own.")).toBeInTheDocument();
  });
});

describe("useStepDismissal", () => {
  beforeEach(() => window.localStorage.clear());
  afterEach(() => window.localStorage.clear());

  it("keeps a dismissal per repo and per step, and restores it", () => {
    const { result } = renderHook(() => useStepDismissal("repo-1", "coverage_missing"));
    expect(result.current.dismissed).toBe(false);
    act(() => result.current.dismiss());
    expect(result.current.dismissed).toBe(true);
    expect(window.localStorage.getItem("repowise.step.repo-1.coverage_missing")).toBe("1");

    const other = renderHook(() => useStepDismissal("repo-2", "coverage_missing"));
    expect(other.result.current.dismissed).toBe(false);
    const again = renderHook(() => useStepDismissal("repo-1", "coverage_missing"));
    expect(again.result.current.dismissed).toBe(true);

    const moving = renderHook(({ rule }) => useStepDismissal("repo-1", rule), {
      initialProps: { rule: "coverage_missing" },
    });
    expect(moving.result.current.dismissed).toBe(true);
    moving.rerender({ rule: "coverage_stale" });
    expect(moving.result.current.dismissed).toBe(false);

    act(() => result.current.restore());
    expect(window.localStorage.getItem("repowise.step.repo-1.coverage_missing")).toBeNull();
  });
});
