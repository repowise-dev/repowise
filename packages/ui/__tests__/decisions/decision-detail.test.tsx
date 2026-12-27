import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { SWRConfig } from "swr";
import type { ReactElement } from "react";
import { DecisionDetail } from "../../src/decisions/decision-detail.js";
import type { DecisionDetailAdapter } from "../../src/decisions/decision-detail-adapter.js";
import type {
  DecisionLineageEntry,
  DecisionRecord,
} from "@repowise-dev/types/decisions";

const toastSuccess = vi.fn();
const toastError = vi.fn();
vi.mock("sonner", () => ({
  toast: {
    success: (...a: unknown[]) => toastSuccess(...a),
    error: (...a: unknown[]) => toastError(...a),
  },
}));

function makeDecision(over: Partial<DecisionRecord> = {}): DecisionRecord {
  return {
    id: "d1",
    repository_id: "repo-1",
    title: "Use SWR for client fetching",
    status: "proposed",
    context: "We need a caching client.",
    decision: "Adopt SWR across dashboards.",
    rationale: "Dedupes requests and revalidates cheaply.",
    alternatives: ["React Query"],
    consequences: ["One more peer dependency"],
    affected_files: ["src/app.tsx"],
    affected_modules: ["app"],
    tags: ["frontend"],
    source: "inline_marker",
    evidence_commits: ["abcdef123456"],
    evidence_file: null,
    evidence_line: null,
    confidence: 0.8,
    staleness_score: 0,
    superseded_by: null,
    last_code_change: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-02T00:00:00Z",
    ...over,
  };
}

function makeAdapter(over: Partial<DecisionDetailAdapter> = {}): DecisionDetailAdapter {
  return {
    cacheKey: "repo-1:d1",
    repoId: "repo-1",
    getLineage: vi.fn(async () => [] as DecisionLineageEntry[]),
    getEvidence: vi.fn(async () => []),
    listSiblingIds: vi.fn(async () => ["d1"]),
    listModuleSuggestions: vi.fn(async () => []),
    patchDecision: vi.fn(async () => undefined),
    decisionsHref: () => "/repos/repo-1/decisions",
    decisionHref: (id) => `/repos/repo-1/decisions/${id}`,
    commitsHref: (opts) =>
      `/repos/repo-1/commits${opts?.commit ? `?commit=${opts.commit}` : ""}`,
    hotspotsHref: () => "/repos/repo-1/code-health?tab=hotspots",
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

/** Opens the record's More menu, unless it is open, and scopes to it. */
function openMore() {
  if (!screen.queryByRole("menu")) fireEvent.click(screen.getByRole("button", { name: "More" }));
  return within(screen.getByRole("menu"));
}

beforeEach(() => {
  toastSuccess.mockClear();
  toastError.mockClear();
});

describe("DecisionDetail", () => {
  it("renders the record body and governance affordances", () => {
    renderView(<DecisionDetail decision={makeDecision()} adapter={makeAdapter()} />);

    expect(screen.getByRole("heading", { name: "Use SWR for client fetching" })).toBeInTheDocument();
    expect(screen.getByText("Adopt SWR across dashboards.")).toBeInTheDocument();
    expect(screen.getByText("React Query")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /All decisions/ })).toHaveAttribute(
      "href",
      "/repos/repo-1/decisions",
    );
  });

  it("confirms a proposed decision in one click and offers an undo", async () => {
    const adapter = makeAdapter();
    renderView(<DecisionDetail decision={makeDecision()} adapter={adapter} />);

    fireEvent.click(screen.getByRole("button", { name: "Put in force" }));

    await waitFor(() =>
      expect(adapter.patchDecision).toHaveBeenCalledWith({ status: "active" }),
    );
    expect(toastSuccess).toHaveBeenCalledWith(
      "Decision accepted",
      expect.objectContaining({ action: expect.objectContaining({ label: "Undo" }) }),
    );
  });

  // The Undo the toast offers after a review, pressed.
  async function pressToastUndo(label: string) {
    await waitFor(() => expect(toastSuccess).toHaveBeenCalledWith(label, expect.anything()));
    const call = toastSuccess.mock.calls.find((c) => c[0] === label)!;
    await act(async () => {
      (call[1] as { action: { onClick: () => void } }).action.onClick();
    });
  }

  it("puts an accepted decision back where it was when the host can undo a review", async () => {
    const undoReview = vi.fn(async () => ({ status: "proposed" as const }));
    const adapter = makeAdapter({ undoReview });
    renderView(<DecisionDetail decision={makeDecision()} adapter={adapter} />);

    fireEvent.click(screen.getByRole("button", { name: "Put in force" }));
    await pressToastUndo("Decision accepted");

    await waitFor(() => expect(undoReview).toHaveBeenCalledTimes(1));
    expect(toastSuccess).toHaveBeenCalledWith("Undone. It is back where it was.");
    expect(adapter.patchDecision).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Put in force" })).toBeInTheDocument();
  });

  it("puts a dismissed decision back too", async () => {
    const undoReview = vi.fn(async () => ({ status: "proposed" as const }));
    renderView(<DecisionDetail decision={makeDecision()} adapter={makeAdapter({ undoReview })} />);

    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Dismiss" }));
    await pressToastUndo("Decision dismissed");

    await waitFor(() => expect(undoReview).toHaveBeenCalledTimes(1));
    expect(toastSuccess).toHaveBeenCalledWith("Undone. It is back where it was.");
  });

  it("undoes an accepted decision from the page through the host, showing what it reports", async () => {
    const undoReview = vi.fn(async () => ({ status: "proposed" as const }));
    const adapter = makeAdapter({ undoReview });
    renderView(<DecisionDetail decision={makeDecision({ status: "active" })} adapter={adapter} />);

    fireEvent.click(openMore().getByRole("menuitem", { name: /^Undo/ }));

    await waitFor(() => expect(undoReview).toHaveBeenCalledTimes(1));
    expect(await screen.findByRole("button", { name: "Put in force" })).toBeInTheDocument();
    expect(toastSuccess).toHaveBeenCalledWith("Undone. It is back where it was.");
    expect(adapter.patchDecision).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("says why the host refused to undo, and leaves the decision as it was", async () => {
    const undoReview = vi.fn(async () => {
      throw new Error("The latest review is Asha's. Accept or dismiss it instead.");
    });
    renderView(
      <DecisionDetail decision={makeDecision({ status: "active" })} adapter={makeAdapter({ undoReview })} />,
    );

    fireEvent.click(openMore().getByRole("menuitem", { name: /^Undo/ }));

    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith(
        "Couldn't undo: The latest review is Asha's. Accept or dismiss it instead.",
      ),
    );
    // The toast fires before the pending state clears.
    await waitFor(() => expect(openMore().getByRole("menuitem", { name: /^Undo/ })).toBeEnabled());
  });

  it("asks to dismiss from the page's Undo when the host cannot undo a review", async () => {
    const adapter = makeAdapter();
    renderView(<DecisionDetail decision={makeDecision({ status: "active" })} adapter={adapter} />);

    fireEvent.click(openMore().getByRole("menuitem", { name: /^Undo/ }));

    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(adapter.patchDecision).not.toHaveBeenCalled();
  });

  it("asks to dismiss instead when the host cannot undo a review", async () => {
    renderView(<DecisionDetail decision={makeDecision()} adapter={makeAdapter()} />);

    fireEvent.click(screen.getByRole("button", { name: "Put in force" }));
    await pressToastUndo("Decision accepted");

    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(toastSuccess).not.toHaveBeenCalledWith("Undone. It is back where it was.");
  });

  it("dismisses a proposal as a tombstone, not as a deprecation", async () => {
    // The button sent `deprecated`, which the engine keeps re-deriving on every
    // index — so a dismissed proposal came back. `dismissed` is the status that
    // is skipped on re-extraction and hidden from listings.
    const adapter = makeAdapter();
    renderView(<DecisionDetail decision={makeDecision()} adapter={adapter} />);

    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Dismiss" }));

    await waitFor(() =>
      expect(adapter.patchDecision).toHaveBeenCalledWith({ status: "dismissed" }),
    );
  });

  it("renders the evolution timeline when the lineage chain is non-trivial", async () => {
    const adapter = makeAdapter({
      getLineage: vi.fn(
        async (): Promise<DecisionLineageEntry[]> => [
          { id: "d0", title: "Original", status: "deprecated", source: "cli", relation: "supersedes" },
          { id: "d1", title: "Use SWR", status: "proposed", source: "inline_marker", relation: null },
        ],
      ),
    });
    renderView(<DecisionDetail decision={makeDecision()} adapter={adapter} />);

    expect(await screen.findByText("Evolution")).toBeInTheDocument();
  });

  it("renders a dash instead of 'Invalid Date' when created_at is missing", () => {
    renderView(
      <DecisionDetail
        decision={makeDecision({ created_at: undefined as unknown as string })}
        adapter={makeAdapter()}
      />,
    );
    // The meta ribbon is a <dl>: the label is the term, the value the
    // definition, so they are no longer one "Created: —" string.
    const term = screen.getByText("Recorded");
    expect(term.nextElementSibling).toHaveTextContent("—");
    expect(screen.queryByText(/Invalid Date/i)).not.toBeInTheDocument();
  });

  it("says when the governed code last moved, once the field is populated", () => {
    // The line is guarded on the field, which no writer filled until the
    // staleness pass began deriving it, so it had never rendered.
    renderView(
      <DecisionDetail
        decision={makeDecision({ last_code_change: "2026-03-04T05:06:07Z" })}
        adapter={makeAdapter()}
      />,
    );

    expect(screen.getByText(/Affected files last changed/)).toBeInTheDocument();
    expect(screen.queryByText(/Invalid Date/i)).not.toBeInTheDocument();
  });

  it("says nothing about the governed code when the date is unknown", () => {
    renderView(<DecisionDetail decision={makeDecision()} adapter={makeAdapter()} />);

    expect(screen.queryByText(/Affected files last changed/)).not.toBeInTheDocument();
  });

  it("reports what moved as a count, not as a proportion", () => {
    // Was "Staleness 42%" in a meta ribbon. A proportion has no reading at a
    // glance; the count it is a proportion of does.
    renderView(
      <DecisionDetail
        decision={makeDecision({
          staleness_score: 0.42,
          affected_files: ["a.ts", "b.ts", "c.ts", "d.ts", "e.ts", "f.ts"],
        })}
        adapter={makeAdapter()}
      />,
    );
    expect(screen.queryByText("Staleness")).not.toBeInTheDocument();
    expect(screen.queryByText("42%")).not.toBeInTheDocument();
    expect(
      screen.getByText(/3 of its 6 files have changed since it was recorded/),
    ).toBeInTheDocument();
  });

  it("says outright when a record cannot be checked at all", () => {
    // An unscoped record scores 0.0 and used to render exactly like a record
    // whose code had not moved. Two meanings, one encoding.
    renderView(
      <DecisionDetail
        decision={makeDecision({ affected_files: [], staleness_score: 0 })}
        adapter={makeAdapter()}
      />,
    );
    expect(
      screen.getByText(/names no files, so whether the code moved/),
    ).toBeInTheDocument();
  });

  it("states the quiet case rather than leaving it blank", () => {
    renderView(
      <DecisionDetail
        decision={makeDecision({
          affected_files: ["a.ts", "b.ts"],
          staleness_score: 0,
        })}
        adapter={makeAdapter()}
      />,
    );
    expect(
      screen.getByText(
        "All 2 files it names are still tracked and unchanged since it was recorded or last accepted.",
      ),
    ).toBeInTheDocument();
  });

  it("drops confidence from the ribbon, since it restated the source beside it", () => {
    renderView(
      <DecisionDetail
        decision={makeDecision({ confidence: 0.844 })}
        adapter={makeAdapter()}
      />,
    );
    expect(screen.queryByText("Confidence")).not.toBeInTheDocument();
    expect(screen.queryByText("84%")).not.toBeInTheDocument();
  });

  it("explains what Confirm/Dismiss do next to the buttons", () => {
    renderView(<DecisionDetail decision={makeDecision()} adapter={makeAdapter()} />);
    expect(
      screen.getByText(/Put in force saves this as a decision your team follows/),
    ).toBeInTheDocument();
  });

  it("copies the host's review prompt for a candidate, in place of the generic one", async () => {
    const writeText = vi.fn(async () => undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    const reviewPrompt = vi.fn((d: DecisionRecord) => `review ${d.id}`);
    renderView(<DecisionDetail decision={makeDecision()} adapter={makeAdapter({ reviewPrompt })} />);

    expect(screen.queryByRole("button", { name: "More" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Copy prompt" }));

    await waitFor(() => expect(writeText).toHaveBeenCalledWith("review d1"));
  });

  it("copies the verification prompt where the host has none for the record", async () => {
    const writeText = vi.fn(async (_text: string) => undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    const reviewPrompt = vi.fn(() => "x");
    renderView(
      <DecisionDetail decision={makeDecision({ status: "active" })} adapter={makeAdapter({ reviewPrompt })} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Copy prompt" }));

    await waitFor(() => expect(writeText).toHaveBeenCalled());
    expect(writeText.mock.calls[0]![0]).toContain("Use SWR for client fetching");
    expect(reviewPrompt).not.toHaveBeenCalled();
  });

  it("has one main button for a decision in force, with every other action under More", async () => {
    const writeText = vi.fn(async () => undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    const loadRecordPrompt = vi.fn(async (kind: string) => `${kind} it`);
    renderView(
      <DecisionDetail
        decision={makeDecision({ status: "active", currency: "active" })}
        adapter={makeAdapter({ loadRecordPrompt, setPinned: vi.fn() })}
      />,
    );

    for (const name of [/veto/i, /pin/i, /undo/i, /deprecate/i, /enforce/i]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    }
    fireEvent.click(screen.getByRole("button", { name: "Copy prompt" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("edit it"));

    const agent = within(openMore().getByRole("group", { name: "Hand to your agent" }));
    expect(agent.getAllByRole("menuitem").map((i) => i.textContent)).toEqual([
      "Copy prompt to veto it",
      "Copy prompt to pin it",
      "Check it against the code",
      "Enforce it in the code",
    ]);
    const manual = within(openMore().getByRole("group", { name: "Do it yourself" }));
    expect(manual.getAllByRole("menuitem")).toHaveLength(3);
    fireEvent.click(agent.getByRole("menuitem", { name: "Copy prompt to veto it" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("veto it"));
  });

  it("says so when the server refuses the record's prompt", async () => {
    const loadRecordPrompt = vi.fn(async () => {
      throw new Error("422");
    });
    renderView(<DecisionDetail decision={makeDecision()} adapter={makeAdapter({ loadRecordPrompt })} />);

    fireEvent.click(screen.getByRole("button", { name: "Copy prompt" }));

    expect(await screen.findByText(/Couldn't copy the prompt/)).toBeInTheDocument();
  });

  it("offers the enforcement prompt only for active decisions", () => {
    const { unmount } = renderView(
      <DecisionDetail decision={makeDecision({ status: "active" })} adapter={makeAdapter()} />,
    );
    expect(openMore().getByRole("menuitem", { name: "Enforce it in the code" })).toBeInTheDocument();
    unmount();

    renderView(<DecisionDetail decision={makeDecision()} adapter={makeAdapter()} />);
    expect(screen.queryByRole("button", { name: "More" })).not.toBeInTheDocument();
  });

  it("pins a decision in force through the host, and marks it pinned", async () => {
    const setPinned = vi.fn(async () => undefined);
    renderView(
      <DecisionDetail
        decision={makeDecision({ status: "active", currency: "active" })}
        adapter={makeAdapter({ setPinned })}
      />,
    );

    expect(screen.queryByText("Pinned")).not.toBeInTheDocument();
    const more = openMore();
    await act(async () => {
      fireEvent.click(more.getByRole("menuitem", { name: /^Pin/ }));
    });

    expect(setPinned).toHaveBeenCalledWith(true);
    expect(screen.getByText("Pinned")).toBeInTheDocument();
    expect(openMore().getByRole("menuitem", { name: /^Unpin/ })).toBeInTheDocument();
  });

  it("offers no pin on a background record, or where the host cannot pin", () => {
    const { unmount } = renderView(
      <DecisionDetail decision={makeDecision()} adapter={makeAdapter({ setPinned: vi.fn() })} />,
    );
    expect(screen.queryByRole("button", { name: "More" })).not.toBeInTheDocument();
    unmount();

    renderView(
      <DecisionDetail decision={makeDecision({ status: "active" })} adapter={makeAdapter()} />,
    );
    expect(openMore().queryByRole("menuitem", { name: /^Pin/ })).not.toBeInTheDocument();
  });

  it("renders a host-supplied linked-issues slot, and nothing when omitted", () => {
    const withSlot = makeAdapter({
      renderLinkedIssues: () => <div>JIRA-123 linked</div>,
    });
    const { unmount } = renderView(
      <DecisionDetail decision={makeDecision()} adapter={withSlot} />,
    );
    expect(screen.getByText("JIRA-123 linked")).toBeInTheDocument();
    unmount();

    renderView(<DecisionDetail decision={makeDecision()} adapter={makeAdapter()} />);
    expect(screen.queryByText("JIRA-123 linked")).not.toBeInTheDocument();
  });
});
