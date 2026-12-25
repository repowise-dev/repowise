import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { SWRConfig } from "swr";
import type { ReactElement } from "react";

import { DocDriftView } from "../../src/doc-drift/doc-drift-view.js";
import type { DocDriftAdapter } from "../../src/doc-drift/doc-drift-adapter.js";
import type {
  DocDriftFinding,
  DocDriftResponse,
} from "@repowise-dev/types/doc-drift";

/** One section per document, named by its path. */
const TABLE = { name: "docs/architecture.md" };
const CLI_TABLE = { name: "docs/cli.md" };
/** The detail panel and the prompt modal are both dialogs; name tells them apart. */
const PANEL = /architecture\.md\s*:42/;
/** The one filter. */
const KIND = "Kind of reference";
const PROMPT = /Documentation fix prompt/i;

const COVERAGE = /covers only references the check can follow/;
const BASIS =
  "Covers only references this detector can resolve; uncheckable ones are neither counted nor reported.";

const FINDINGS: DocDriftFinding[] = [
  {
    id: "f1",
    file_path: "docs/architecture.md",
    line_number: 42,
    kind: "path",
    target: "src/auth.py",
    confidence: 0.9,
    origin: "path_no_candidate",
    reason: "No file matches this path.",
    raw: "src/auth.py",
    context: "The resolver lives in src/auth.py.",
    evidence: [
      "docs/architecture.md:42 states `src/auth.py`",
      "resolution: no-candidate",
      "under: Architecture > Resolvers",
    ],
    fingerprint: "fp1",
    suggestion: "src/auth/",
    suggestion_basis: "package_split",
  },
  {
    id: "f2",
    file_path: "docs/cli.md",
    line_number: 7,
    kind: "anchor",
    target: "docs/cli.md#usage",
    confidence: 0.5,
    origin: "anchor_no_heading",
    reason: "No heading slugs to this fragment.",
    raw: "#usage",
    context: "See [usage](#usage).",
    evidence: [],
    fingerprint: "fp2",
  },
];

function response(over: Partial<DocDriftResponse> = {}): DocDriftResponse {
  return {
    findings: FINDINGS,
    findings_emitted: FINDINGS.length,
    summary: {
      findings_total: FINDINGS.length,
      documents: 2,
      confidence: { high: 1, medium: 1, low: 0 },
      by_kind: { anchor: 1, path: 1 },
      findings_basis: BASIS,
    },
    unavailable: null,
    ...over,
  };
}

/** The shape the engine returns when it will not answer: a cause, no summary. */
function refusal(reason: string): DocDriftResponse {
  return response({
    findings: [],
    findings_emitted: 0,
    summary: null,
    unavailable: reason as DocDriftResponse["unavailable"],
  });
}

function makeAdapter(over: Partial<DocDriftAdapter> = {}): DocDriftAdapter {
  return {
    cacheKey: "repo-1",
    listFindings: vi.fn(async () => response()),
    documentHref: (path, line) =>
      `/repos/repo-1/files/${path}${line ? `#L${line}` : ""}`,
    navigate: vi.fn(),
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

describe("DocDriftView", () => {
  it("marks findings new since the last update and counts them in the lede", async () => {
    const [first, second] = FINDINGS;
    const listFindings = vi.fn(async () =>
      response({
        findings: [{ ...first!, is_new: true }, second!],
        summary: { ...response().summary!, new_since_last_update: 1 },
      }),
    );
    renderView(<DocDriftView adapter={makeAdapter({ listFindings })} />);

    const table = await screen.findByRole("region", TABLE);
    expect(within(table).getAllByText(/\(new\)/)).toHaveLength(1);
    expect(screen.getByText(/1 new since the last update/)).toBeTruthy();
  });

  it("leads with the count and names the documents to edit", async () => {
    renderView(<DocDriftView adapter={makeAdapter()} />);

    const table = await screen.findByRole("region", TABLE);
    expect(screen.getByRole("heading", { name: /architecture\.md$/ })).toBeTruthy();
    expect(within(table).getByText("src/auth.py")).toBeTruthy();
  });

  it("never shows a count without saying what it covers", async () => {
    // Most references in a real tree are uncheckable; a bare figure claims a
    // coverage this detector does not have.
    renderView(<DocDriftView adapter={makeAdapter()} />);
    expect(await screen.findByText(COVERAGE)).toBeTruthy();
  });

  it("refuses rather than reporting an unchecked repository as clean", async () => {
    const adapter = makeAdapter({
      listFindings: vi.fn(async () =>
        refusal("not_computed"),
      ),
    });
    renderView(<DocDriftView adapter={adapter} />);

    expect(
      await screen.findByText(/has not been checked yet/i),
    ).toBeTruthy();
    // The one thing it must not render: an empty table reading as a clean tree.
    expect(screen.queryByRole("region", TABLE)).toBeNull();
    expect(screen.queryByText(/No documentation drift found/i)).toBeNull();
  });

  it("tells a stale index apart from a failed read", async () => {
    const adapter = makeAdapter({
      listFindings: vi.fn(async () =>
        refusal("drift_read_failed"),
      ),
    });
    renderView(<DocDriftView adapter={adapter} />);

    // "Reindex" is wrong advice for a locked database, so the copy must not
    // give it here.
    const message = await screen.findByText(/Re-indexing will not help/i);
    expect(message).toBeTruthy();
  });

  it("offers a way out of a transient read failure", async () => {
    // Nothing revalidates on focus, so without this the tab is stranded until
    // a full page reload.
    const listFindings = vi
      .fn()
      .mockResolvedValueOnce(
        refusal("drift_read_failed"),
      )
      .mockResolvedValue(response());
    renderView(<DocDriftView adapter={makeAdapter({ listFindings })} />);

    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("region", TABLE)).toBeTruthy();
  });

  it("does not offer a retry where retrying cannot change the answer", async () => {
    const adapter = makeAdapter({
      listFindings: vi.fn(async () =>
        refusal("index_predates_doc_drift"),
      ),
    });
    renderView(<DocDriftView adapter={adapter} />);

    await screen.findByText(/older than the documentation check/i);
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("degrades rather than unmounting on a cause it does not know", async () => {
    const adapter = makeAdapter({
      listFindings: vi.fn(async () =>
        // A newer engine may grow the vocabulary; a hard lookup would take
          // the whole tab down with it.
          refusal("some_future_cause"),
      ),
    });
    renderView(<DocDriftView adapter={adapter} />);

    expect(
      await screen.findByText(/documentation drift is unavailable/i),
    ).toBeTruthy();
  });

  it("reports a genuinely clean repository as clean", async () => {
    const adapter = makeAdapter({
      listFindings: vi.fn(async () =>
        response({
          findings: [],
          findings_emitted: 0,
          summary: {
            findings_total: 0,
            documents: 0,
            confidence: { high: 0, medium: 0, low: 0 },
            by_kind: {},
            findings_basis: BASIS,
          },
        }),
      ),
    });
    renderView(<DocDriftView adapter={adapter} />);

    expect(await screen.findByText(/No documentation drift found/i)).toBeTruthy();
  });

  it("says so when the page is a slice of the repository", async () => {
    const adapter = makeAdapter({
      listFindings: vi.fn(async () =>
        response({
          findings_emitted: 2,
          summary: { ...response().summary!, findings_total: 40 },
        }),
      ),
    });
    renderView(<DocDriftView adapter={adapter} />);

    expect(await screen.findByText(/Showing the first 2 of 40/i)).toBeTruthy();
  });

  it("narrows the summary with the rows, not just the rows", async () => {
    const listFindings = vi.fn(async (opts?: { kind?: string }) =>
      opts?.kind === "path"
        ? response({
            findings: [FINDINGS[0]!],
            findings_emitted: 1,
            summary: { ...response().summary!, findings_total: 1, documents: 1, by_kind: { path: 1 } },
          })
        : response(),
    );
    renderView(<DocDriftView adapter={makeAdapter({ listFindings })} />);

    await screen.findByRole("heading", { name: /^2 references in 2 documents do not match/ });
    fireEvent.change(screen.getByLabelText(KIND), { target: { value: "path" } });

    expect(
      await screen.findByRole("heading", { name: /^1 reference in 1 document does not match/ }),
    ).toBeTruthy();
    expect(screen.queryByRole("region", CLI_TABLE)).toBeNull();
  });

  it("keeps the reference filter clearable after it is used", async () => {
    // A selected filter that erases its own alternatives is a dead end.
    renderView(<DocDriftView adapter={makeAdapter()} />);
    await screen.findByRole("region", TABLE);

    const select = screen.getByLabelText(KIND);
    fireEvent.change(select, { target: { value: "path" } });

    await waitFor(() => {
      const options = within(select as HTMLSelectElement).getAllByRole("option");
      expect(options.map((o) => o.textContent)).toEqual([
        "All kinds (2)",
        "Headings (1)",
        "Files (1)",
      ]);
    });
  });

  it("does not offer a reference filter a repository cannot use", async () => {
    const adapter = makeAdapter({
      listFindings: vi.fn(async () =>
        response({
          findings: [FINDINGS[0]!],
          findings_emitted: 1,
          summary: { ...response().summary!, by_kind: { path: 1 } },
        }),
      ),
    });
    renderView(<DocDriftView adapter={adapter} />);

    await screen.findByRole("region", TABLE);
    expect(screen.queryByLabelText(KIND)).toBeNull();
  });

  it("shows the failure rather than an empty list when the fetch fails", async () => {
    const adapter = makeAdapter({
      listFindings: vi.fn(async () => {
        throw new Error("boom");
      }),
    });
    renderView(<DocDriftView adapter={adapter} />);

    expect(
      await screen.findByText(/Couldn't load documentation drift/i),
    ).toBeTruthy();
  });

  it("lets a host supply its own failure card", async () => {
    const adapter = makeAdapter({
      listFindings: vi.fn(async () => {
        throw new Error("boom");
      }),
    });
    renderView(
      <DocDriftView
        adapter={adapter}
        renderError={() => <p>Sign in to see this</p>}
      />,
    );

    expect(await screen.findByText("Sign in to see this")).toBeTruthy();
  });

  it("opens the detail panel rather than navigating away", async () => {
    // The row used to jump to the document's file page, which for a markdown
    // file renders an empty shell: no symbols, no edges, none of the evidence.
    const navigate = vi.fn();
    renderView(<DocDriftView adapter={makeAdapter({ navigate })} />);

    const table = await screen.findByRole("region", TABLE);
    fireEvent.click(within(table).getByText("src/auth.py"));

    expect(await screen.findByRole("dialog", { name: PANEL })).toBeTruthy();
    expect(navigate).not.toHaveBeenCalled();
  });

  it("shows the evidence the row has no room for", async () => {
    renderView(<DocDriftView adapter={makeAdapter()} />);
    const table = await screen.findByRole("region", TABLE);
    fireEvent.click(within(table).getByText("src/auth.py"));

    // The line as written, the heading trail and the resolver's trace all
    // arrive with every finding and were previously discarded.
    expect(await screen.findByText(/The resolver lives in src\/auth\.py\./)).toBeTruthy();
    expect(screen.getByText("Architecture > Resolvers")).toBeTruthy();
    // The verdict slug is said in words.
    expect(screen.getByText(/No file in the repository has this name/)).toBeTruthy();
    expect(screen.queryByText(/no-candidate/)).toBeNull();
  });

  it("shows the likely replacement only when the engine found one", async () => {
    renderView(<DocDriftView adapter={makeAdapter()} />);
    const table = await screen.findByRole("region", TABLE);
    const cliTable = screen.getByRole("region", CLI_TABLE);
    fireEvent.click(within(table).getByText("src/auth.py"));

    const panel = await screen.findByRole("dialog", { name: PANEL });
    expect(within(panel).getByText("Likely now")).toBeTruthy();
    expect(within(panel).getByText("src/auth/")).toBeTruthy();
    expect(within(panel).getByText("Became a package")).toBeTruthy();

    fireEvent.click(within(cliTable).getByText("#usage"));
    const other = await screen.findByRole("dialog", { name: /cli\.md\s*:7/ });
    expect(within(other).queryByText("Likely now")).toBeNull();
  });

  it("repeats what a finding does and does not claim where the action is", async () => {
    renderView(<DocDriftView adapter={makeAdapter()} />);
    const table = await screen.findByRole("region", TABLE);
    fireEvent.click(within(table).getByText("src/auth.py"));

    const panel = await screen.findByRole("dialog", { name: PANEL });
    expect(within(panel).getByText(/not a proven mistake/)).toBeTruthy();
  });

  it("reaches the document from the panel, not from the row", async () => {
    const navigate = vi.fn();
    renderView(<DocDriftView adapter={makeAdapter({ navigate })} />);
    const table = await screen.findByRole("region", TABLE);
    fireEvent.click(within(table).getByText("src/auth.py"));

    fireEvent.click(await screen.findByRole("link", { name: /Open document/i }));
    await waitFor(() =>
      expect(navigate).toHaveBeenCalledWith(
        "/repos/repo-1/files/docs/architecture.md#L42",
      ),
    );
  });

  it("hands one finding to an agent from its row", async () => {
    renderView(<DocDriftView adapter={makeAdapter()} />);
    const table = await screen.findByRole("region", TABLE);

    fireEvent.click(
      within(table).getByRole("button", {
        name: "Fix docs/architecture.md:42 with AI",
      }),
    );

    expect(await screen.findByRole("dialog", { name: PROMPT })).toBeTruthy();
    // Only one: the detail panel stays shut.
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
  });

  it("builds a prompt naming the document as the thing to edit", async () => {
    renderView(<DocDriftView adapter={makeAdapter()} />);
    const table = await screen.findByRole("region", TABLE);
    fireEvent.click(
      within(table).getByRole("button", {
        name: "Fix docs/architecture.md:42 with AI",
      }),
    );

    const prompt = (await screen.findByRole("dialog", { name: PROMPT })).textContent ?? "";
    // The direction of the claim is the one thing this prompt must not invert.
    expect(prompt).toContain("`docs/architecture.md:42` claims `src/auth.py` exists");
    expect(prompt).toContain("Edit the document, not the code.");
    // And it has to leave room for a deliberate example to be correct.
    expect(prompt).toContain("Some findings are correct as written.");
    expect(prompt).toContain("Likely replacement: `src/auth/` (Became a package)");
  });

  it("can hand the whole slice over at once", async () => {
    renderView(<DocDriftView adapter={makeAdapter()} />);
    await screen.findByRole("region", TABLE);

    fireEvent.click(screen.getByRole("button", { name: "Fix these with AI" }));
    const prompt = (await screen.findByRole("dialog", { name: PROMPT })).textContent ?? "";
    expect(prompt).toContain("docs/architecture.md:42");
    expect(prompt).toContain("docs/cli.md:7");
  });

  it("groups rows under their document, in reading order", async () => {
    const early: DocDriftFinding = { ...FINDINGS[0]!, id: "f0", line_number: 3, target: "src/old.py" };
    const adapter = makeAdapter({
      listFindings: vi.fn(async () =>
        response({ findings: [FINDINGS[1]!, FINDINGS[0]!, early], findings_emitted: 3 }),
      ),
    });
    renderView(<DocDriftView adapter={adapter} />);

    const table = await screen.findByRole("region", TABLE);
    const headings = screen
      .getAllByRole("heading", { level: 3 })
      .map((h) => h.querySelector("[data-path]")?.getAttribute("data-path"));
    expect(headings).toEqual(["docs/architecture.md", "docs/cli.md"]);
    const rows = within(table).getAllByRole("listitem");
    expect(rows.map((r) => within(r).getByText(/^Line /).textContent?.trim())).toEqual([
      "Line 3",
      "Line 42",
    ]);
  });

  it("opens narrowed to a deep-linked document", async () => {
    const listFindings = vi.fn(async () => response());
    renderView(
      <DocDriftView
        adapter={makeAdapter({ listFindings })}
        initialDocument="docs/cli.md"
      />,
    );

    await screen.findByRole("region", CLI_TABLE);
    expect(listFindings).toHaveBeenCalledWith(
      expect.objectContaining({ document: "docs/cli.md" }),
    );
    // Rows follow the selection even when a host's server ignores the filter.
    expect(screen.queryByRole("region", TABLE)).toBeNull();
  });

  it("offers the way back from one document", async () => {
    const listFindings = vi.fn(async (opts?: { document?: string }) => {
      const findings = FINDINGS.filter((f) => !opts?.document || f.file_path === opts.document);
      return response({ findings, findings_emitted: findings.length });
    });
    renderView(
      <DocDriftView adapter={makeAdapter({ listFindings })} initialDocument="docs/cli.md" />,
    );
    await screen.findByRole("region", CLI_TABLE);

    fireEvent.click(screen.getByRole("button", { name: "Show all" }));
    expect(await screen.findByRole("region", TABLE)).toBeTruthy();
  });

  it("does not call a repository clean when only the chosen document is", async () => {
    const listFindings = vi.fn(async (opts?: { document?: string }) =>
      opts?.document
        ? response({
            findings: [],
            findings_emitted: 0,
            summary: { ...response().summary!, findings_total: 0, documents: 0, by_kind: {} },
          })
        : response(),
    );
    renderView(
      <DocDriftView adapter={makeAdapter({ listFindings })} initialDocument="README.md" />,
    );

    expect(await screen.findByText("Nothing to fix here")).toBeTruthy();
    expect(screen.getByText(COVERAGE)).toBeTruthy();
    expect(screen.queryByText(/No documentation drift found/i)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show all" }));
    expect(await screen.findByRole("region", TABLE)).toBeTruthy();
  });

  it("says each finding as one sentence, with no score", async () => {
    const base = FINDINGS[0]!;
    const findings: DocDriftFinding[] = [
      base,
      { ...base, id: "l", line_number: 50, kind: "link", target: "docs/a.md" },
      { ...base, id: "h", line_number: 51, kind: "anchor", target: "docs/b.md#%E4%B8%8D" },
      { ...base, id: "c", line_number: 52, kind: "command", target: "make:build", raw: "make build" },
      { ...base, id: "s", line_number: 53, kind: "symbol", target: "Old", raw: "Old" },
      { ...base, id: "g", line_number: 54, confidence: 0.5, origin: "path_no_candidate_in_guide" },
      { ...base, id: "w", line_number: 55, confidence: 0.5 },
      { ...base, id: "u", line_number: 56, kind: "someday" },
    ].map((f, i) => (i === 0 ? f : { ...f, suggestion: null }));
    const adapter = makeAdapter({
      listFindings: vi.fn(async () => response({ findings, findings_emitted: findings.length })),
    });
    renderView(<DocDriftView adapter={adapter} />);

    const rows = within(await screen.findByRole("region", TABLE)).getAllByRole("listitem");
    expect(rows.map((r) => within(r).getAllByRole("button")[0]!.textContent)).toEqual([
      "Line 42 names src/auth.py, which does not existLikely now src/auth/",
      "Line 50 links to docs/a.md, which does not exist",
      "Line 51 links to the heading #不, which docs/b.md does not have",
      "Line 52 names the command make build, which does not exist",
      "Line 53 names Old, which is no longer in the code",
      "Line 54 names src/auth.py, which does not exist (may be an example)",
      "Line 55 names src/auth.py, which does not exist (less certain)",
      "Line 56 names src/auth.py, which could not be found",
    ]);
  });

  it("keeps to one document on a host whose server answers for the repository", async () => {
    const listFindings = vi.fn(async (opts?: { kind?: string }) => {
      if (opts?.kind) return new Promise<DocDriftResponse>(() => {});
      return response({
        findings: [...FINDINGS, { ...FINDINGS[1]!, id: "f3", kind: "path", target: "x.py" }],
        findings_emitted: 3,
        summary: { ...response().summary!, findings_total: 900, documents: 40 },
      });
    });
    renderView(
      <DocDriftView adapter={makeAdapter({ listFindings })} initialDocument="docs/cli.md" />,
    );

    // Its count, not the repository's, and the cap still said.
    await screen.findByRole("heading", { name: /^2 references in 1 document/ });
    expect(screen.getByText(/Showing the first 3 of 900/)).toBeTruthy();

    // While the next answer loads, other documents' rows must not appear.
    fireEvent.change(screen.getByLabelText(KIND), { target: { value: "path" } });
    await waitFor(() => expect(listFindings).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("region", CLI_TABLE)).toBeTruthy();
    expect(screen.queryByRole("region", TABLE)).toBeNull();
  });

  it("says the list was cut when a document has nothing in it", async () => {
    const listFindings = vi.fn(async () =>
      response({ summary: { ...response().summary!, findings_total: 900 } }),
    );
    renderView(
      <DocDriftView adapter={makeAdapter({ listFindings })} initialDocument="README.md" />,
    );
    await screen.findByText("Nothing to fix here");
    expect(screen.getByText(/Showing the first 2 of 900/)).toBeTruthy();
  });

  it("names the one place a command was looked up", async () => {
    const command = (id: string, target: string, raw: string, line_number: number) => ({
      ...FINDINGS[0]!, id, kind: "command", target, raw, line_number,
    });
    const findings = [
      command("m", "make:build", "make build", 1),
      command("n", "npm:build", "npm run build", 2),
    ];
    const adapter = makeAdapter({
      listFindings: vi.fn(async () => response({ findings, findings_emitted: 2 })),
    });
    renderView(<DocDriftView adapter={adapter} />);

    fireEvent.click(await screen.findByText("make build"));
    expect(await screen.findByText("No Makefile has a target with this name.")).toBeTruthy();
    fireEvent.click(screen.getAllByText("npm run build")[0]!);
    expect(await screen.findByText("No package.json has a script with this name.")).toBeTruthy();
  });
});
