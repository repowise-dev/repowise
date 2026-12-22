import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { RepoRows, type RepoRow } from "../../src/overview/repo-rows.js";

function row(overrides: Partial<RepoRow> = {}): RepoRow {
  return {
    id: "r1",
    name: "repowise",
    localPath: "/home/me/code/repowise",
    href: "/repos/r1/overview",
    status: "indexed",
    health: 7.4,
    fileCount: 3600,
    hotspotCount: 364,
    docPageCount: 4059,
    docFreshPageCount: 3797,
    deadExportCount: 19,
    updatedAt: null,
    indexBehind: false,
    ...overrides,
  };
}

describe("RepoRows", () => {
  it("gives every figure the noun it counts", () => {
    render(<RepoRows repos={[row()]} />);

    // "3,600" alone reads as nothing in particular. The unit is what makes it
    // a fact rather than a decoration.
    expect(screen.getByText(/3,600 files/)).toBeTruthy();
    expect(screen.getByText(/364 hotspots/)).toBeTruthy();
    expect(screen.getByText(/19 unused exports/)).toBeTruthy();
    expect(screen.getByText(/94% of 4,059 doc pages fresh/)).toBeTruthy();
  });

  it("renders no marker when a repo is current", () => {
    // A badge every row carries says nothing. A quiet list is a healthy list.
    render(<RepoRows repos={[row()]} />);

    expect(screen.queryByText("Index behind HEAD")).toBeNull();
    expect(screen.queryByText("Ready to index")).toBeNull();
  });

  it("marks a repo whose index is behind the checkout", () => {
    render(<RepoRows repos={[row({ indexBehind: true })]} />);

    expect(screen.getByText("Index behind HEAD")).toBeTruthy();
  });

  it("treats an unknown freshness comparison as unremarkable", () => {
    // `null` means the check could not run, which is not the same as behind.
    render(<RepoRows repos={[row({ indexBehind: null })]} />);

    expect(screen.queryByText("Index behind HEAD")).toBeNull();
  });

  it("shows a dash rather than a zero for a repo with no health snapshot", () => {
    // A 0.0 in red would report "analysed, and terrible" about a repository
    // nobody has analysed.
    render(<RepoRows repos={[row({ health: null })]} />);

    expect(screen.queryByText("0.0")).toBeNull();
    expect(screen.getByTitle(/No health snapshot yet/).textContent).toBe("—");
  });

  it("reads the score on the five canonical bands", () => {
    render(
      <RepoRows
        repos={[
          row({ id: "a", name: "alpha", health: 9.1 }),
          row({ id: "b", name: "beta", health: 7.4 }),
          row({ id: "c", name: "gamma", health: 3.0 }),
        ]}
      />,
    );

    expect(screen.getByText("Excellent")).toBeTruthy();
    expect(screen.getByText("Good")).toBeTruthy();
    expect(screen.getByText("At risk")).toBeTruthy();
  });

  // One scale everywhere: a 7.7 repo reads Good in green here, as on its own
  // Overview, the system map and every file pill.
  it("reads 7.7 as Good, as every other health surface does", () => {
    render(<RepoRows repos={[row({ health: 7.7 })]} />);

    const word = screen.getByText("Good");
    expect(word.getAttribute("style")).toContain("var(--color-success)");
    expect(screen.queryByText("Warning")).toBeNull();
  });

  it("does not quote figures for a repo that was never indexed", () => {
    render(
      <RepoRows repos={[row({ status: "needs_index", health: null, fileCount: 0 })]} />,
    );

    expect(screen.getByText("Ready to index")).toBeTruthy();
    expect(screen.getByText(/Index it to see/)).toBeTruthy();
    expect(screen.queryByText(/0 files/)).toBeNull();
  });

  it("renders a row with nowhere to go as text, not a link back to this page", () => {
    const { container } = render(
      <RepoRows
        repos={[row({ status: "needs_index", href: null, health: null })]}
        actionsFor={() => <button type="button">Index now</button>}
      />,
    );

    expect(container.querySelector("a")).toBeNull();
    expect(screen.getByText("repowise")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Index now" })).toBeTruthy();
  });

  it("tells a missing directory to restore or remove it, never to index it", () => {
    render(<RepoRows repos={[row({ status: "missing_dir", href: null, health: null })]} />);

    expect(screen.getByText("Directory unavailable")).toBeTruthy();
    expect(screen.getByText(/Restore the checkout there, or remove the repository/)).toBeTruthy();
    expect(screen.queryByText(/Index it/)).toBeNull();
  });

  it("says a first index is running instead of quoting zeros", () => {
    render(
      <RepoRows
        repos={[row({ fileCount: 0, health: null, activity: { kind: "indexing" } })]}
      />,
    );

    expect(screen.getByText("Indexing")).toBeTruthy();
    expect(screen.getByText(/First index running/)).toBeTruthy();
    expect(screen.queryByText(/0 files/)).toBeNull();
  });

  it("keeps a failed index's reason beside the figures it still has", () => {
    render(
      <RepoRows
        repos={[row({ activity: { kind: "failed", reason: "disk full" }, indexBehind: true })]}
      />,
    );

    expect(screen.getByText("Index failed")).toBeTruthy();
    expect(screen.getByText("The last index failed: disk full")).toBeTruthy();
    expect(screen.getByText(/3,600 files/)).toBeTruthy();
    // One marker per row: the failure outranks the stale index.
    expect(screen.queryByText("Index behind HEAD")).toBeNull();
  });

  it("quotes no zeros for a first index that failed", () => {
    render(
      <RepoRows
        repos={[row({ fileCount: 0, health: null, activity: { kind: "failed", reason: null } })]}
      />,
    );

    expect(screen.getByText("The last index failed.")).toBeTruthy();
    expect(screen.queryByText(/0 files/)).toBeNull();
  });

  it("names the commit an index was built from under its sync time", () => {
    render(
      <RepoRows repos={[row({ updatedAt: "2026-12-01T00:00:00Z", indexedCommit: "abc1234" })]} />,
    );

    expect(screen.getByText("abc1234")).toBeTruthy();
  });

  it("aligns comparable figures in labelled columns", () => {
    const { container } = render(
      <RepoRows repos={[row(), row({ id: "r2", name: "api", hotspotCount: 12 })]} />,
    );

    // One label row for the eye, and each cell named for a screen reader.
    const header = container.querySelector("[aria-hidden]")!;
    expect(header.textContent).toContain("Hotspot files");
    expect(header.textContent).toContain("Docs fresh");
    expect(screen.getAllByText("Hotspot files:", { exact: false })).toHaveLength(2);
    expect(screen.getByText("364")).toBeTruthy();
    expect(screen.getByText("12")).toBeTruthy();
  });

  it("shows the checkout path only where it says more than the name", () => {
    render(
      <RepoRows
        repos={[
          row({ id: "a", name: "backend", localPath: "backend" }),
          row({ id: "b", name: "repowise", localPath: "." }),
          row({ id: "c", name: "api", localPath: "services/api" }),
        ]}
      />,
    );
    expect(screen.queryByText("backend", { selector: "p" })).toBeNull();
    expect(screen.queryByText(".")).toBeNull();
    expect(screen.getByText("services/api")).toBeTruthy();
    expect(screen.getByText("backend").getAttribute("title")).toBe("backend");
  });

  it("keeps the action column on a row with no action, so its figures stay aligned", () => {
    const { container } = render(
      <RepoRows
        repos={[row({ id: "a" }), row({ id: "b", name: "quiet" })]}
        actionsFor={(r) => (r.id === "a" ? <button type="button">Sync</button> : null)}
      />,
    );
    const columns = container.querySelectorAll("li > div > div:last-child");
    expect(columns).toHaveLength(2);
    expect(columns[1]!.className).toContain("@4xl:flex");
  });

  it("takes its words from the host", () => {
    render(
      <RepoRows
        repos={[row({ indexBehind: true })]}
        copy={{ markBehind: "索引落后于 HEAD", files: (n) => `${n} 个文件` }}
      />,
    );

    expect(screen.getByText("索引落后于 HEAD")).toBeTruthy();
    expect(screen.getByText(/3,600 个文件/)).toBeTruthy();
  });

  it("renders row actions outside the row link", () => {
    // A button nested in an anchor is invalid and swallows its own clicks, so
    // the two are siblings. This is the assertion that catches a regression
    // back to the nested form.
    const { container } = render(
      <RepoRows repos={[row()]} actionsFor={() => <button type="button">Delete</button>} />,
    );

    const anchor = container.querySelector("a");
    expect(anchor).toBeTruthy();
    expect(anchor?.querySelector("button")).toBeNull();
    expect(screen.getByRole("button", { name: "Delete" })).toBeTruthy();
  });

  it("does not truncate the repository name", () => {
    // A title needing an ellipsis means the layout is wrong, and a directory
    // name is exactly the string somebody is scanning for.
    const long = "a-very-long-monorepo-name-that-would-be-cut-by-a-fixed-width-column";
    const { container } = render(<RepoRows repos={[row({ name: long })]} />);

    expect(screen.getByText(long)).toBeTruthy();
    expect(container.querySelector(".truncate")).toBeNull();
  });
});
