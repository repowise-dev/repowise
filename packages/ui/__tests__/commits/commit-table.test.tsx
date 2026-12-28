import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Commit } from "@repowise-dev/types/git";
import { CommitKindControl, CommitList, CommitTable } from "../../src/commits/commit-table";

const emptyCommitFeed: Commit[] = [];

describe("commit table empty states", () => {
  it("explains when the unfiltered repository has no indexed commits", () => {
    render(<CommitTable commits={emptyCommitFeed} sort="date" kind="all" />);

    expect(screen.getByText("No commits indexed")).toBeInTheDocument();
  });

  it("keeps the filter chips visible when an active filter has no matches", () => {
    render(
      <CommitTable
        commits={emptyCommitFeed}
        sort="date"
        kind="high"
        onKindChange={() => undefined}
      />,
    );

    expect(screen.getByText("No matches")).toBeInTheDocument();
    expect(screen.queryByText("No commits indexed")).not.toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "All" })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "High size and spread" })).toBeInTheDocument();
  });

  it("renders Size and spread column header and sort option", () => {
    const commitItem: Commit = {
      sha: "9e51b06e65c4f28834aa2037a63e082da0ab4cf5",
      short_sha: "9e51b06",
      author_name: "Dev",
      author_email: "dev@example.com",
      committed_at: "2026-09-19T12:00:00Z",
      subject: "test commit",
      lines_added: 10,
      lines_deleted: 2,
      files_changed: 1,
      dirs_changed: 1,
      subsystems_changed: 1,
      entropy: 0,
      is_fix: false,
      change_risk_score: 2.4,
      change_risk_level: "low",
      risk_percentile: 50,
      review_priority: "moderate",
    };
    render(<CommitTable commits={[commitItem]} sort="risk" kind="all" />);

    expect(screen.getAllByText("Size and spread").length).toBeGreaterThan(0);
  });
});

describe("commit list empty window", () => {
  it("names the window and offers all time when only the window narrows", () => {
    // The default past month on a repo whose last commit is older read
    // "No matches. Try adjusting your search or filters" to a reader who had
    // set neither.
    const onAction = vi.fn();
    render(
      <CommitList
        commits={[]}
        narrowed
        emptyWindow={{ title: "No commits in the past month", actionLabel: "Show all time", onAction }}
      />,
    );
    expect(screen.queryByText("No matches")).toBeNull();
    expect(screen.getByText("No commits in the past month")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show all time" }));
    expect(onAction).toHaveBeenCalledTimes(1);
  });

  it("keeps the search message when a search is what emptied the list", () => {
    render(
      <CommitList
        commits={[]}
        narrowed
        search="fix"
        emptyWindow={{ title: "No commits in the past month", actionLabel: "Show all time", onAction: () => {} }}
      />,
    );
    expect(screen.getByText("No matches")).toBeInTheDocument();
  });
});

describe("commit kind control", () => {
  it("shows no count on the size chip when the host leaves it out", () => {
    render(<CommitKindControl value="all" onChange={() => {}} counts={{ all: 120, fixes: 9 }} />);
    expect(screen.getByText("120")).toBeInTheDocument();
    expect(screen.getByText("9")).toBeInTheDocument();
    expect(screen.queryByText("40")).not.toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/undefined|NaN/);
  });
});
