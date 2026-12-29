import { configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeAll, describe, expect, it, vi } from "vitest";

import { PerformanceView } from "../../src/health/performance-view";
import { buildMeasuredFunctionsPrompt } from "../../src/health/ai-prompts/measured-functions-prompt";
import { rowLocation, rowSubject } from "../../src/health/performance/measured-format";
import { symbolSubject } from "../../src/health/performance/presentation";
import { adapter, opportunity, page, resolvedDetail } from "./fixtures/performance";
import {
  evidenceAdapter,
  measured,
  measuredRow,
  measuredRun,
  NOTHING_MEASURED,
  PROD_CLAIM,
  RUNS,
  runSummary,
  routesOnly,
  statementsOnly,
  withBenchmarks,
} from "./fixtures/runtime-evidence";

configure({ asyncUtilTimeout: 5000 });
beforeAll(async () => {
  await import("../../src/health/performance/drawer");
  await import("../../src/health/ai-prompt-modal");
});

const table = () => screen.findByRole("list", { name: "Measured in cli build" });

describe("PerformanceView runtime evidence", () => {
  it("shows capped test counts without overstating test coverage", async () => {
    const getMeasured = vi.fn(async (opts: { runId?: string; limit?: number } = {}) => {
      const res = await measured(opts);
      const testLists = [
        ["test_a", "test_b", "test_c"],
        ["test_a", "test_b"],
        ["test_a"],
        [],
        null,
      ];
      const rows = res.measured?.rows.map((row, i) => ({
        ...row,
        tests: i < testLists.length ? testLists[i]! : row.tests,
      }));
      return { ...res, measured: res.measured && { ...res.measured, rows: rows! } };
    });
    render(<PerformanceView adapter={adapter({ ...evidenceAdapter(), getMeasured })} />);
    const rows = within(await table()).getAllByRole("listitem");
    expect(rows).toHaveLength(5);
    expect(within(rows[1]!).getByText("2 tests")).toBeTruthy();
    expect(within(rows[2]!).getByText("1 test")).toBeTruthy();
    expect(within(rows[3]!).getByText("no tests found")).toBeTruthy();
    expect(within(rows[4]!).getByText("tests unknown")).toBeTruthy();
    expect(within(rows[0]!).getByText("3+ tests")).toBeTruthy();
  });

  it("shows the run's time, its split once and its ranked functions", async () => {
    render(<PerformanceView adapter={adapter(evidenceAdapter())} />);
    const rows = within(await table()).getAllByRole("listitem");
    expect(rows).toHaveLength(5);
    expect(within(rows[0]!).getByText("render_block")).toBeTruthy();
    expect(within(rows[0]!).getByText("2.9%")).toBeTruthy();
    expect(within(rows[0]!).getByText("2.5 to 3.4% · 154 samples")).toBeTruthy();
    expect(within(rows[0]!).getByText("dana 62%")).toBeTruthy();
    // A null test map is unknown, never "no tests".
    expect(within(rows[1]!).getByText("tests unknown")).toBeTruthy();
    expect(within(rows[1]!).getByText("No static finding")).toBeTruthy();

    // A row is its name, bar and share; the rest opens on click.
    const first = within(rows[0]!).getByRole("button", { name: "render_block" });
    const detail = document.getElementById(first.getAttribute("aria-controls")!)!;
    expect(detail.hidden).toBe(true);
    fireEvent.click(first);
    expect(detail.hidden).toBe(false);
    expect(within(detail).getByText("2.5 to 3.4% · 154 samples")).toBeTruthy();

    const header = document.querySelector("[data-run-overview]") as HTMLElement;
    expect(within(header).getByText("cli build")).toBeTruthy();
    expect(within(header).getByText(/^measured /)).toBeTruthy();
    fireEvent.focus(within(header).getByRole("button", { name: "About this run" }));
    expect(
      (await screen.findAllByText("entry point · pyinstrument · 5,312 samples · at 4f9c2a1, the indexed commit")).length,
    ).toBeGreaterThan(0);
    // The split says how much is repo code, and nothing repeats it.
    expect(document.body.textContent).not.toContain("Repo code explains");
    expect(screen.queryByRole("list", { name: /spent its time/ })).toBeNull();
    expect(
      screen.getByText(/41 functions measured in test and tooling code are counted, not listed/),
    ).toBeTruthy();
  });

  it("scales self and wait bars together and shows only the wait cost on a wait row", async () => {
    const evidence = evidenceAdapter();
    evidence.listEvidenceRuns.mockResolvedValue({
      ...RUNS,
      runs: [runSummary({ unit: "s", total_value: 10 })],
    });
    evidence.getMeasured.mockImplementation(async (opts = {}) => {
      const view = await measured(opts);
      const rows = [
        measuredRow({ share: 0.325, share_low: 0.3, share_high: 0.35, wait_share: null }),
        measuredRow({
          symbol_id: "src/build.py::wait_for_build",
          rank: 2,
          share: 0,
          samples: 0,
          wait_share: 0.65,
          inclusive: 0.66,
        }),
      ];
      return { ...view, measured: view.measured && { ...view.measured, rows, total: rows.length } };
    });
    render(<PerformanceView adapter={adapter(evidence)} />);
    const [self, wait] = within(await table()).getAllByRole("listitem");
    expect(within(wait!).getByText("waits 65.0%")).toBeTruthy();
    expect(within(wait!).getByText("waits 6.5 s · total 6.6 s")).toBeTruthy();
    expect(wait!.textContent).not.toMatch(/samples|2.5 to 3.4%|self with libraries/);
    expect(within(self!).getByText("32.5%")).toBeTruthy();
    const bars = (row: HTMLElement) => row.querySelectorAll("span[style*='width']");
    expect(bars(wait!)).toHaveLength(1);
    expect(bars(wait!)[0]).toHaveStyle({ width: "100%" });
    expect(bars(self!)[0]).toHaveStyle({ width: "50%" });
  });

  it("reads one run's rows, and every row of it on Show all", async () => {
    const evidence = evidenceAdapter();
    render(<PerformanceView adapter={adapter(evidence)} />);
    await table();
    expect(evidence.getMeasured).toHaveBeenCalledWith({ limit: 0 });
    expect(evidence.getMeasured).toHaveBeenCalledWith({ runId: "run-cli", limit: 5 });
    expect(screen.getByText(/Showing 5 of 7 ranked functions/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show all 7" }));
    await waitFor(() => expect(within(screen.getByRole("list", { name: "Measured in cli build" })).getAllByRole("listitem")).toHaveLength(7));
    expect(evidence.getMeasured).toHaveBeenCalledWith({ runId: "run-cli", limit: 100 });
  });

  it("switches the workload from the lens", async () => {
    render(<PerformanceView adapter={adapter(evidenceAdapter())} />);
    await table();
    fireEvent.click(screen.getByRole("radio", { name: /cli serve/ }));
    const rows = within(await screen.findByRole("list", { name: "Measured in cli serve" })).getAllByRole("listitem");
    expect(within(rows[0]!).getByText("tokenize")).toBeTruthy();
    expect(screen.getByRole("heading", { name: /Where the time goes/ })).toBeTruthy();
  });

  it("lists each benchmark with the function it measures and its figures per operation", async () => {
    const getMeasured = vi.fn(withBenchmarks(measured));
    render(<PerformanceView adapter={adapter({ ...evidenceAdapter(), getMeasured })} />);
    await table();
    const list = await screen.findByRole("list", { name: "Benchmarks in go test -bench" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByText("BenchmarkParse")).toBeTruthy();
    expect(within(rows[0]!).getByRole("link", { name: "Parse" })).toBeTruthy();
    expect(within(rows[0]!).getByText("1,234.5 ns/op · 12 allocs/op · 2,048 B/op")).toBeTruthy();
    // No function named: the benchmark and its numbers only, no claim.
    expect(within(rows[1]!).getByText("BenchmarkMisc/small")).toBeTruthy();
    expect(within(rows[1]!).queryByText(/measures/)).toBeNull();
    expect(within(rows[1]!).getByText("88 ns/op · 0 allocs/op")).toBeTruthy();
    expect(screen.getByText(/go test -bench · at 4f9c2a1/)).toBeTruthy();
    expect(getMeasured).toHaveBeenCalledWith({ runId: "run-gobench", limit: 5 });
    // A benchmark never leads: the lens offers only the ranked workloads.
    expect(screen.queryByRole("radio", { name: /go test -bench/ })).toBeNull();
  });

  it("shows the benchmarks when they are the only runtime evidence", async () => {
    const getMeasured = vi.fn(withBenchmarks(null));
    render(
      <PerformanceView
        adapter={adapter({ getMeasured, listEvidenceRuns: async () => ({ ...RUNS, runs: [] }) })}
      />,
    );
    const list = await screen.findByRole("list", { name: "Benchmarks in go test -bench" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    expect(screen.getByRole("heading", { name: "Benchmarks" })).toBeTruthy();
    expect(screen.queryByText("Repo code explains")).toBeNull();
    expect(screen.queryByRole("list", { name: /^Measured in/ })).toBeNull();
  });

  it("lists production statement rows when they are the only runtime evidence", async () => {
    const getMeasured = vi.fn(statementsOnly);
    const statementRun = runSummary({
      run_id: "run-pg",
      kind: "statement_stats",
      workload: "postgres:hosted",
      class: "production",
      environment: "production",
      tool: null,
      window: { start: null, end: null, base_commit: null, claim: PROD_CLAIM },
    });
    render(
      <PerformanceView
        adapter={adapter({
          getMeasured,
          listEvidenceRuns: async () => ({ ...RUNS, runs: [statementRun] }),
        })}
      />,
    );
    const list = await screen.findByRole("list", { name: "Statements in postgres:hosted" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    expect(within(rows[0]!).getByText("explore_repos")).toBeTruthy();
    expect(within(rows[0]!).getByText("33.0%")).toBeTruthy();
    expect(within(rows[0]!).getByText("6 calls · mean 102 ms")).toBeTruthy();
    const checkText = within(rows[0]!).getByText(
      "Check a fix: compare this row in the next postgres:hosted window",
    );
    expect(checkText).toBeTruthy();
    expect(checkText.className).toContain("whitespace-pre-line");
    expect(within(rows[1]!).getByText("346 calls · mean 0.9 ms")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Production statements" })).toBeTruthy();
    expect(screen.getByText("postgres:hosted · 42 statements · 1,854 ms stored")).toBeTruthy();
    // The window claim on the run line; the unattributed shares as one quiet line, on no row.
    expect(screen.getAllByText(PROD_CLAIM).length).toBeGreaterThan(0);
    expect(screen.getByText("On no single function: 23.0% ambiguous · 6.0% unjoined.")).toBeTruthy();
    expect(within(list).queryByText(/ambiguous/)).toBeNull();
    expect(getMeasured).toHaveBeenCalledWith({ runId: "run-pg", limit: 5 });
    // Statements never lead: no profile strip, no workload lens, no ranked table.
    expect(screen.queryByText("Repo code explains")).toBeNull();
    expect(screen.queryByRole("radio", { name: /postgres:hosted/ })).toBeNull();
    expect(screen.queryByRole("list", { name: /^Measured in/ })).toBeNull();
  });

  it("lists production route rows by handler when they are the only runtime evidence", async () => {
    const getMeasured = vi.fn(routesOnly);
    render(<PerformanceView adapter={adapter({ getMeasured, listEvidenceRuns: async () => ({ ...RUNS, runs: [] }) })} />);
    const list = await screen.findByRole("list", { name: "Routes in api" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByText("get_repo")).toBeTruthy();
    expect(within(rows[0]!).getByText("GET /repos/{repo_id}")).toBeTruthy();
    expect(within(rows[0]!).getByText("41.0%")).toBeTruthy();
    expect(within(rows[0]!).getByText("320 requests · mean 12.5 ms · p95 80 ms · 2 errors")).toBeTruthy();
    expect(within(rows[1]!).getByText("175 requests · mean 12.5 ms · p95 80 ms")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Production routes" })).toBeTruthy();
    expect(screen.getByText("api · 1,200 requests · 12 routes · 9,876 ms stored")).toBeTruthy();
    expect(screen.getByText("On no single function: 5.0% unjoined.")).toBeTruthy();
    expect(getMeasured).toHaveBeenCalledWith({ runId: "run-api", limit: 5 });
    // Routes never lead, and the statements group stays away.
    expect(screen.queryByRole("heading", { name: "Production statements" })).toBeNull();
    expect(screen.queryByRole("list", { name: /^Measured in/ })).toBeNull();
  });

  it("keeps a window whose statements joined no function, with its split and no list", async () => {
    const getMeasured = vi.fn(async (opts: { runId?: string; limit?: number } = {}) => {
      const view = await statementsOnly(opts);
      // What the route sends: nothing ranks, and the window still lists its run.
      return {
        ...view,
        basis: "unknown" as const,
        status: "not_ranked" as const,
        statements: { ...view.statements!, rows: [], total: 0 },
      };
    });
    render(
      <PerformanceView adapter={adapter({ getMeasured, listEvidenceRuns: async () => RUNS })} />,
    );
    expect(
      await screen.findByText("On no single function: 23.0% ambiguous · 6.0% unjoined."),
    ).toBeTruthy();
    expect(screen.getAllByText(PROD_CLAIM).length).toBeGreaterThan(0);
    expect(screen.getByRole("heading", { name: "Production statements" })).toBeTruthy();
    expect(screen.getByText("postgres:hosted · 42 statements · 1,854 ms stored")).toBeTruthy();
    expect(screen.queryByRole("list", { name: /^Statements in/ })).toBeNull();
  });

  it("shows runtime evidence on an index with no performance analysis", async () => {
    const unanalyzed = page({
      items: [],
      total: 0,
      has_more: false,
      next_offset: null,
      summary: { status: "unavailable", total: 0, with_plan_total: 0 },
    });
    render(
      <PerformanceView
        adapter={adapter({
          getMeasured: vi.fn(statementsOnly),
          listEvidenceRuns: async () => RUNS,
          getPerformanceOpportunities: async () => unanalyzed,
        })}
      />,
    );
    // The measured statements show, and the notice speaks for the empty queue only.
    const list = await screen.findByRole("list", { name: "Statements in postgres:hosted" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(3);
    expect(screen.getByText("This index has not been analyzed for performance")).toBeTruthy();
    expect(screen.queryByRole("radiogroup", { name: "Scope" })).toBeNull();
  });

  it("names a production run's window on its run line and in the runs list", async () => {
    const window = { start: null, end: null, base_commit: null, claim: PROD_CLAIM };
    const evidence = evidenceAdapter();
    evidence.getMeasured.mockImplementation(async (opts = {}) => {
      const view = await measured(opts);
      return {
        ...view,
        measured: view.measured && {
          ...view.measured,
          runs: view.measured.runs.map((r) =>
            r.run_id === "run-cli" ? { ...r, workload_class: "production", window } : r,
          ),
        },
      };
    });
    evidence.listEvidenceRuns.mockImplementation(async () => ({
      ...RUNS,
      runs: RUNS.runs.map((r) => (r.run_id === "run-cli" ? { ...r, class: "production", window } : r)),
    }));
    render(<PerformanceView adapter={adapter(evidence)} />);
    await table();
    expect(screen.getByText(PROD_CLAIM)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Runs/ }));
    const runs = await screen.findByRole("table");
    expect(within(runs).getByText(PROD_CLAIM)).toBeTruthy();
    // Only the production run carries a claim.
    expect(within(runs).getAllByText(/in production over/)).toHaveLength(1);
  });

  it("adds nothing for runs that are not production and no statements", async () => {
    render(<PerformanceView adapter={adapter(evidenceAdapter())} />);
    await table();
    fireEvent.click(screen.getByRole("button", { name: /Runs/ }));
    await screen.findByRole("table");
    expect(screen.queryByText(/in production/)).toBeNull();
    expect(screen.queryByRole("heading", { name: "Production statements" })).toBeNull();
    expect(screen.queryByRole("list", { name: /^Statements in/ })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Production routes" })).toBeNull();
  });

  it("says when repo code barely explains the run and names what changed since", async () => {
    const getMeasured = vi.fn(async (opts: { runId?: string; limit?: number } = {}) => {
      const res = await measured(opts);
      const runs = res.measured?.runs.map((run) =>
        run.run_id === "run-cli"
          ? {
              ...run,
              note: "faster code of its own moves this run little",
              changed_since: [{ symbol_id: "src/render/page.py::render_page", share: 0.09 }],
            }
          : run,
      );
      return { ...res, measured: res.measured && { ...res.measured, runs: runs! } };
    });
    render(<PerformanceView adapter={adapter({ ...evidenceAdapter(), getMeasured })} />);
    await table();
    expect(
      screen.getByText("Faster code of its own moves this run little."),
    ).toBeTruthy();
    expect(screen.getByText(/Changed since this run, so not ranked:/)).toBeTruthy();
    expect(screen.getByText("render_page")).toBeTruthy();
  });

  it("names the function that holds the run through a shared helper, even with no repo split", async () => {
    const reason =
      "holds 77% of the run, 0% in its own code and 98% through run_async, a helper other callers share: act here before the rows under it, then measure the run again";
    const getMeasured = vi.fn(async (opts: { runId?: string; limit?: number } = {}) => {
      const res = await measured(opts);
      const runs = res.measured?.runs.map((run) =>
        run.run_id === "run-cli"
          ? {
              ...run,
              repo_self_share: null,
              covering: [
                {
                  symbol_id: "src/cli/persist.py::load_queue",
                  share: 0.77,
                  through: "src/cli/console.py::run_async",
                  reason,
                },
              ],
            }
          : run,
      );
      return { ...res, measured: res.measured && { ...res.measured, runs: runs! } };
    });
    render(<PerformanceView adapter={adapter({ ...evidenceAdapter(), getMeasured })} />);
    await table();
    expect(screen.getByText("load_queue")).toBeTruthy();
    expect(screen.getByText(/a helper other callers share: act here before the rows under it/)).toBeTruthy();
  });

  it("says on each row whether to act, and why not when not", async () => {
    const getMeasured = vi.fn(async (opts: { runId?: string; limit?: number } = {}) => {
      const res = await measured(opts);
      const rows = res.measured?.rows.map((row, i) =>
        i === 0
          ? {
              ...row,
              next_step: { rule: "filesystem", why: "stat calls", next: "walk with os.scandir", callee: "is_file", share: 0.9 },
              verdict: { kind: "act" as const },
            }
          : i === 1
            ? {
                ...row,
                verdict: {
                  kind: "waits" as const,
                  reason: "72% of its time is in end, which finishes and sends the response",
                },
              }
            : row,
      );
      return { ...res, measured: res.measured && { ...res.measured, rows: rows! } };
    });
    render(<PerformanceView adapter={adapter({ ...evidenceAdapter(), getMeasured })} />);
    const rows = within(await table()).getAllByRole("listitem");
    expect(within(rows[0]!).getByText("Act: walk with os.scandir")).toBeTruthy();
    expect(
      within(rows[1]!).getByText("Waits: 72% of its time is in end, which finishes and sends the response"),
    ).toBeTruthy();
    // A row with no verdict adds no line.
    expect(within(rows[2]!).queryByText(/^(Act|Waits|Covered|Expected|Investigate):/)).toBeNull();
  });

  it("names the callers that construct a constructor row's class", async () => {
    const getMeasured = vi.fn(async (opts: { runId?: string; limit?: number } = {}) => {
      const res = await measured(opts);
      const rows = res.measured?.rows.map((row, i) =>
        i === 0
          ? {
              ...row,
              symbol_id: "src/io/streams.py::OutputStreamFactory::__init__",
              callers: ["src/cli.py::build", "src/cli.py::Cli::serve", "src/io/reset.py::reset"],
              constructed_by: ["src/cli.py::build", "src/cli.py::Cli::serve"],
            }
          : row,
      );
      return { ...res, measured: res.measured && { ...res.measured, rows: rows! } };
    });
    render(<PerformanceView adapter={adapter({ ...evidenceAdapter(), getMeasured })} />);
    const rows = within(await table()).getAllByRole("listitem");
    expect(within(rows[0]!).getByText("build, serve construct OutputStreamFactory")).toBeTruthy();
    expect(within(rows[1]!).queryByText(/construct/)).toBeNull();
  });

  it("titles a closure row by its closure and says where its time runs", async () => {
    const getMeasured = vi.fn(async (opts: { runId?: string; limit?: number } = {}) => {
      const res = await measured(opts);
      const rows = res.measured?.rows.map((row, i) =>
        i === 0
          ? {
              ...row,
              label: "setState, a closure defined in createStoreImpl (line 66)",
              closure: { share: 0.99, line: 66, name: "setState" },
            }
          : row,
      );
      return { ...res, measured: res.measured && { ...res.measured, rows: rows! } };
    });
    render(<PerformanceView adapter={adapter({ ...evidenceAdapter(), getMeasured })} />);
    const rows = within(await table()).getAllByRole("listitem");
    expect(within(rows[0]!).getByText("setState, a closure defined in createStoreImpl (line 66)")).toBeTruthy();
    expect(within(rows[0]!).getByText(/^Closure: 99% of its time runs in the closure while/)).toBeTruthy();
    expect(within(rows[1]!).queryByText(/^Closure:/)).toBeNull();
    // The location under the title points at the closure's line, not the defining function's start.
    const location = rows[0]!.querySelector("a")!.textContent;
    expect(location).toContain("markdown.py:66");
    expect(location).not.toContain(":88");
  });

  it("shows a profile row's database time under it", async () => {
    const getMeasured = vi.fn(async (opts: { runId?: string; limit?: number } = {}) => {
      const res = await measured(opts);
      const rows = res.measured?.rows.map((row, i) =>
        i === 0
          ? {
              ...row,
              database: {
                run_id: "w1",
                workload_name: "db",
                share: 0.87,
                calls: 1302,
                total_ms: 184800,
                mean_ms: 141.94,
                statements: 2,
              },
            }
          : row,
      );
      return { ...res, measured: res.measured && { ...res.measured, rows: rows! } };
    });
    render(<PerformanceView adapter={adapter({ ...evidenceAdapter(), getMeasured })} />);
    const rows = within(await table()).getAllByRole("listitem");
    expect(
      within(rows[0]!).getByText(
        `Database: its statements took 87% of the "db" window's statement time (2 statements, 1,302 calls, 142 ms mean)`,
      ),
    ).toBeTruthy();
    expect(within(rows[1]!).queryByText(/^Database:/)).toBeNull();
  });

  it("opens the static cause a measured function carries", async () => {
    const getPerformanceOpportunity = vi.fn(async () => resolvedDetail());
    render(<PerformanceView adapter={adapter({ ...evidenceAdapter(), getPerformanceOpportunity })} />);
    const rows = within(await table()).getAllByRole("listitem");
    fireEvent.click(within(rows[0]!).getByRole("button", { name: "render_block" }));
    fireEvent.click(within(rows[0]!).getByRole("button", { name: "1 finding" }));
    await waitFor(() =>
      expect(getPerformanceOpportunity).toHaveBeenCalledWith("perf3_render", expect.anything()),
    );
  });

  it("lists unit-test runs apart, closed until asked for", async () => {
    const evidence = evidenceAdapter();
    render(<PerformanceView adapter={adapter(evidence)} />);
    await table();
    expect(screen.queryByRole("list", { name: "Measured in pytest tests/" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Measured in tests/ }));
    const rows = within(await screen.findByRole("list", { name: "Measured in pytest tests/" })).getAllByRole("listitem");
    expect(within(rows[0]!).getByText("slugify")).toBeTruthy();
    expect(evidence.getMeasured).toHaveBeenCalledWith({ runId: "run-tests", limit: 5 });
  });

  it("lists every stored run, marking one from another commit", async () => {
    render(<PerformanceView adapter={adapter(evidenceAdapter())} />);
    await table();
    fireEvent.click(screen.getByRole("button", { name: /Runs/ }));
    const runs = await screen.findByRole("table");
    expect(within(runs).getAllByRole("row")).toHaveLength(4);
    // No run of its own workload is at the indexed commit to place it against.
    expect(within(runs).getByText("other commit")).toBeTruthy();
    expect(within(runs).getByText("1,240 tests, 2 failed")).toBeTruthy();
    expect(within(runs).getAllByText("96 of 100")).toHaveLength(3);
  });

  it("shows nothing measured when no run ranks anything, or the host cannot ask", async () => {
    const getMeasured = vi.fn(async () => NOTHING_MEASURED);
    const { unmount } = render(<PerformanceView adapter={adapter({ getMeasured })} />);
    await screen.findByText("changes worth making now");
    await waitFor(() => expect(getMeasured).toHaveBeenCalled());
    expect(screen.queryByRole("region", { name: "Runtime evidence" })).toBeNull();
    expect(screen.queryByText("Repo code explains")).toBeNull();
    unmount();

    render(<PerformanceView adapter={adapter()} />);
    await screen.findByText("changes worth making now");
    expect(screen.queryByRole("region", { name: "Runtime evidence" })).toBeNull();
  });

  it("says the ranked functions could not be read instead of dropping the table", async () => {
    const evidence = evidenceAdapter();
    evidence.getMeasured.mockImplementation(async (opts = {}) => {
      if (opts.runId) throw new Error("boom");
      return measured(opts);
    });
    render(<PerformanceView adapter={adapter(evidence)} />);
    expect(await screen.findByText(/Could not read the ranked functions/)).toBeTruthy();
    expect(screen.getByRole("heading", { name: /Where the time goes/ })).toBeTruthy();
  });

  it("says Show all failed instead of keeping the preview as the whole list", async () => {
    const evidence = evidenceAdapter();
    evidence.getMeasured.mockImplementation(async (opts = {}) => {
      if (opts.limit === 100) throw new Error("boom");
      return measured(opts);
    });
    render(<PerformanceView adapter={adapter(evidence)} />);
    await table();
    fireEvent.click(screen.getByRole("button", { name: "Show all 7" }));
    expect(await screen.findByText(/Could not read the ranked functions/)).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Measured in cli build" })).toBeNull();
  });

  it("gives an ordering-only run a rank and no share", async () => {
    const evidence = evidenceAdapter();
    evidence.getMeasured.mockImplementation(async (opts = {}) => {
      const view = await measured(opts);
      const strip = <T extends { share: number | null; share_low: number | null; share_high: number | null }>(r: T) => ({
        ...r,
        share: null,
        share_low: null,
        share_high: null,
      });
      return {
        ...view,
        measured: view.measured && {
          ...view.measured,
          runs: view.measured.runs.map((r) => ({ ...r, ordering_only: true, repo_self_share: null })),
          rows: view.measured.rows.map(strip),
        },
      };
    });
    render(<PerformanceView adapter={adapter(evidence)} />);
    const rows = within(await table()).getAllByRole("listitem");
    expect(within(rows[0]!).getByText("rank 1")).toBeTruthy();
    expect(within(rows[0]!).queryByText("2.9%")).toBeNull();
    expect(screen.queryByText(/Bars are scaled/)).toBeNull();
  });

  it("puts a slim connect row above a queue that has causes and no evidence", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    const { unmount } = render(
      <PerformanceView adapter={adapter()} runtimeEvidence={{ connected: false, found: [] }} />,
    );
    expect(await screen.findByText("Ranked by code shape.")).toBeTruthy();
    expect(screen.queryByText("Add runtime evidence to rank by measured time")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Copy prompt" }));
    await waitFor(() => expect(writeText).toHaveBeenCalled());
    expect(writeText.mock.calls[0]![0]).toContain("repowise evidence setup --format json");
    unmount();

    render(<PerformanceView adapter={adapter()} runtimeEvidence={{ connected: true }} />);
    await screen.findByText("changes worth making now");
    expect(screen.queryByText("Ranked by code shape.")).toBeNull();
  });
});

describe("Runtime evidence marks", () => {
  it("marks a cause with what runtime evidence says, as a word, and nothing else", async () => {
    const base = opportunity();
    const items = [
      opportunity({
        opportunity_id: "perf2_unreached",
        runtime_evidence: { state: "not_exercised", workloads: ["cli build", "bench parse"] },
      }),
      opportunity({ opportunity_id: "perf2_measured", runtime_evidence: { state: "measured", workload: "cli build" } }),
      // An older server says it on the detail view's facets.
      opportunity({ opportunity_id: "perf2_facets", facets: { ...base.facets, confirmed: "query_count" } }),
      base,
    ];
    render(<PerformanceView adapter={adapter({ getPerformanceOpportunities: async () => page({ items }) })} />);
    const row = async (id: string) =>
      (await screen.findAllByRole("listitem")).find(
        (li) => li.getAttribute("data-performance-opportunity") === id,
      )!;
    expect(within(await row("perf2_unreached")).getByText("Not exercised")).toBeTruthy();
    expect(within(await row("perf2_unreached")).getByText("in cli build, bench parse")).toBeTruthy();
    expect(within(await row("perf2_measured")).getByText("Measured")).toBeTruthy();
    expect(within(await row("perf2_measured")).getByText("in cli build")).toBeTruthy();
    expect(within(await row("perf2_facets")).getByText("Confirmed")).toBeTruthy();
    expect(within(await row("perf2_facets")).getByText("by query counts that grow")).toBeTruthy();
    expect(screen.getAllByText(/^(Measured|Confirmed|Not exercised)$/)).toHaveLength(3);
  });

  it("labels evidence from a unit-test run as measured in tests", async () => {
    const items = [
      opportunity({
        opportunity_id: "perf2_in_tests",
        runtime_evidence: { state: "measured", basis: "measured_in_tests", workload: "pytest" },
      }),
      opportunity({
        opportunity_id: "perf2_confirmed_in_tests",
        runtime_evidence: { state: "confirmed", basis: "measured_in_tests" },
      }),
    ];
    render(<PerformanceView adapter={adapter({ getPerformanceOpportunities: async () => page({ items }) })} />);
    const row = async (id: string) =>
      (await screen.findAllByRole("listitem")).find(
        (li) => li.getAttribute("data-performance-opportunity") === id,
      )!;
    expect(within(await row("perf2_in_tests")).getByText("Measured in tests")).toBeTruthy();
    expect(within(await row("perf2_in_tests")).getByText("in pytest")).toBeTruthy();
    expect(within(await row("perf2_confirmed_in_tests")).getByText("Confirmed")).toBeTruthy();
    expect(within(await row("perf2_confirmed_in_tests")).getByText("by a measured test run")).toBeTruthy();
  });

  it("lists the slowest timed tests the route returns, and nothing without them", async () => {
    const getEvidenceTests = vi.fn(async () => ({
      status: "measured" as const,
      command: null,
      runs: [],
      slow_tests: [
        {
          test_id: "tests/test_site.py::test_build",
          test_file: "tests/test_site.py",
          duration_s: 4.213,
          outcome: "failed",
          first_in_class: false,
          workload: "pytest",
        },
      ],
      tests_total: 1240,
      cost: null,
    }));
    const { unmount } = render(
      <PerformanceView adapter={adapter({ ...evidenceAdapter(), getEvidenceTests })} />,
    );
    fireEvent.click(await screen.findByRole("button", { name: /Test time/ }));
    expect(screen.getByText(/1,240 timed tests/)).toBeTruthy();
    expect(screen.getByText("tests/test_site.py::test_build")).toBeTruthy();
    expect(screen.getByText("4.2 s")).toBeTruthy();
    expect(screen.getByText("failed")).toBeTruthy();
    expect(getEvidenceTests).toHaveBeenCalledWith({ limit: 10 });
    unmount();

    render(<PerformanceView adapter={adapter(evidenceAdapter())} />);
    await table();
    expect(screen.queryByRole("button", { name: /Test time/ })).toBeNull();
  });
});

describe("buildMeasuredFunctionsPrompt", () => {
  it.each([0, 0.65])("uses wait share %s without the self interval in the prompt", (wait_share) => {
    const prompt = buildMeasuredFunctionsPrompt({
      run: measuredRun(),
      rows: [measuredRow({ wait_share })],
    });
    expect(prompt).toContain(`waits ${(wait_share * 100).toFixed(1)}% of the run, rank 1`);
    expect(prompt).not.toContain("2.5 to 3.4%");
  });

  it("names the run's basis and each function with its share and interval", () => {
    const prompt = buildMeasuredFunctionsPrompt({
      run: measuredRun(),
      rows: [measuredRow()],
      flavor: "generic",
    });
    expect(prompt).toContain("the entry point workload `cli build` at commit `4f9c2a1`, 5,312 samples");
    expect(prompt).toContain("Repo code itself explains 11.4% of the run");
    expect(prompt).toContain(
      "1. `render_block` in `src/render/markdown.py:88`: 2.9% of the run (2.5 to 3.4%), rank 1",
    );
    expect(prompt).toContain("Symbol id: `src/render/markdown.py::render_block`");
    expect(prompt).toContain("Static performance causes on it: `perf3_render`");
    expect(prompt).toContain("Nearest tests by call graph: `tests/test_markdown.py::test_render`");
    expect(prompt).not.toContain("Benchmark to run");
    expect(prompt).not.toMatch(/—/);
  });

  it("names the tests that ran a function and the benchmark that verifies a fix", () => {
    const prompt = buildMeasuredFunctionsPrompt({
      run: measuredRun(),
      rows: [
        measuredRow({
          tests_basis: "per_test_map",
          verify: "pytest benchmarks/bench_render.py::test_render --benchmark-only",
        }),
      ],
    });
    expect(prompt).toContain("Tests that ran it: `tests/test_markdown.py::test_render`");
    expect(prompt).toContain(
      "Benchmark to run before and after: `pytest benchmarks/bench_render.py::test_render --benchmark-only`",
    );
  });

  it("leads a row with its next step and names a workload rerun as the verify", () => {
    const prompt = buildMeasuredFunctionsPrompt({
      run: measuredRun(),
      rows: [
        measuredRow({
          next_step: {
            rule: "filesystem",
            why: "90% of it is stat calls",
            next: "walk with os.scandir",
            callee: "is_file",
            share: 0.9,
          },
          verify: "repowise perf measure --save before -- cli build\nrepowise perf measure --against before -- cli build",
          verify_basis: "workload",
        }),
      ],
    });
    expect(prompt).toContain("Next step: walk with os.scandir");
    expect(prompt).toContain("Why: 90% of it is stat calls");
    expect(prompt).toContain(
      "How to check a fix: `repowise perf measure --save before -- cli build` then `repowise perf measure --against before -- cli build`",
    );
    expect(prompt).not.toContain("Benchmark to run");
    const production = buildMeasuredFunctionsPrompt({
      run: measuredRun(),
      rows: [measuredRow({ verify: "compare this row in the next prod window", verify_basis: "workload" })],
    });
    expect(production).toContain("How to check a fix: compare this row in the next prod window");
  });

  it("gives a row without a next step its verdict and reason", () => {
    const prompt = buildMeasuredFunctionsPrompt({
      run: measuredRun(),
      rows: [
        measuredRow({
          verdict: { kind: "covered", reason: "state.py drives 100% of it: act there", symbol: "src/state.py::read" },
        }),
      ],
    });
    expect(prompt).toContain("Verdict: covered, state.py drives 100% of it: act there");
  });

  it("names production callers, with the share each measured caller drove", () => {
    const prompt = buildMeasuredFunctionsPrompt({
      run: measuredRun(),
      rows: [
        measuredRow({
          callers: ["src/cli.py::build", "src/render/page.py::render_page"],
          caller_shares: { "src/cli.py::build": 0.82 },
        }),
      ],
    });
    expect(prompt).toContain(
      "Production callers: `src/cli.py::build` (drove 82.0% of its time), `src/render/page.py::render_page`",
    );
  });

  it("marks a caller that constructs the row's class, beside the share it drove", () => {
    const prompt = buildMeasuredFunctionsPrompt({
      run: measuredRun(),
      rows: [
        measuredRow({
          symbol_id: "src/io/streams.py::OutputStreamFactory::__init__",
          callers: ["src/cli.py::build", "src/render/page.py::render_page"],
          caller_shares: { "src/cli.py::build": 0.82 },
          constructed_by: ["src/cli.py::build"],
        }),
      ],
    });
    expect(prompt).toContain(
      "Production callers: `src/cli.py::build` (drove 82.0% of its time, constructs `OutputStreamFactory`), `src/render/page.py::render_page`",
    );
  });

  it("puts a row's database time beside its share, never in it", () => {
    const database = {
      run_id: "w1",
      workload_name: "db",
      share: 0.87,
      calls: 1302,
      total_ms: 184800,
      mean_ms: 141.94,
      statements: 2,
    };
    const prompt = buildMeasuredFunctionsPrompt({ run: measuredRun(), rows: [measuredRow({ database })] });
    expect(prompt).toContain(
      `- Database: its statements took 87% of the "db" window's statement time (2 statements, 1,302 calls, 142 ms mean)`,
    );
    const unshared = buildMeasuredFunctionsPrompt({
      run: measuredRun(),
      rows: [measuredRow({ database: { ...database, share: null, calls: 1, statements: 1, mean_ms: null, total_ms: 0 } })],
    });
    expect(unshared).toContain(`its statements ran in the "db" window, which stored no statement time (1 statement, 1 call)`);
    expect(buildMeasuredFunctionsPrompt({ run: measuredRun(), rows: [measuredRow()] })).not.toContain("Database");
  });

  it("names a closure row by its closure and says where its time runs", () => {
    const row = measuredRow({
      symbol_id: "src/vanilla.ts::createStoreImpl",
      label: "setState, a closure defined in createStoreImpl (line 66)",
      closure: { share: 0.99, line: 66, name: "setState" },
    });
    const prompt = buildMeasuredFunctionsPrompt({ run: measuredRun(), rows: [row] });
    expect(prompt).toContain("1. `setState, a closure defined in createStoreImpl (line 66)` in `src/render/markdown.py:66`");
    expect(prompt).toContain(
      "   - Closure: 99% of its time runs in the closure while the function that defines it is not running (after it returned, or on another thread or task). The symbol id names the function that defines it and the location is the closure's line; the time is in that closure's body.",
    );
    const several = buildMeasuredFunctionsPrompt({
      run: measuredRun(),
      rows: [{ ...row, label: "closures defined in createStoreImpl", closure: { share: 0.7, several: true } }],
    });
    expect(several).toContain("70% of its time runs in closures while");
    expect(several).toContain("The symbol id and location name the function that defines it; the time is in those closures' bodies.");
    expect(several).toContain("` in `src/render/markdown.py:88`");
    // A label without a closure (a template line) keeps the symbol's name, as before.
    const plain = buildMeasuredFunctionsPrompt({ run: measuredRun(), rows: [measuredRow({ label: "template line 27" })] });
    expect(plain).not.toContain("template line 27");
    expect(plain).not.toContain("Closure:");
  });

  it("passes on the run's note and the functions that changed since", () => {
    const prompt = buildMeasuredFunctionsPrompt({
      run: measuredRun({
        note: "faster code of its own moves this run little",
        changed_since: [{ symbol_id: "src/x.py::gone", share: 0.09 }],
      }),
      rows: [measuredRow()],
    });
    expect(prompt).toContain("Note: faster code of its own moves this run little.");
    expect(prompt).toContain("Changed since this run, so no longer ranked: `src/x.py::gone` (9.0%)");
  });

  it("tells the agent where to start when a function holds the run through a shared helper", () => {
    const prompt = buildMeasuredFunctionsPrompt({
      run: measuredRun({
        covering: [
          {
            symbol_id: "src/x.py::load",
            share: 0.5,
            through: "src/x.py::helper",
            reason: "holds 50% of the run",
          },
        ],
      }),
      rows: [measuredRow()],
    });
    expect(prompt).toContain("Start at `src/x.py::load`: it holds 50% of the run.");
  });

  it("gives a rank and no share for an ordering-only run", () => {
    const prompt = buildMeasuredFunctionsPrompt({
      run: measuredRun({ ordering_only: true, repo_self_share: null }),
      rows: [measuredRow({ share: null, share_low: null, share_high: null })],
    });
    expect(prompt).toContain("`src/render/markdown.py:88`: rank 1");
    expect(prompt).toContain("no share is given");
    expect(prompt).not.toContain("Repo code itself explains");
  });
});

describe("Measured row titles and locations", () => {
  it("titles a constructor with its owner so two constructors can be told apart", () => {
    const grammar = measuredRow({ symbol_id: "src/app/grammar.py::Grammar::__init__" });
    const lexer = measuredRow({ symbol_id: "src/app/lexer.py::Lexer::__init__" });
    expect(rowSubject(grammar)).toBe("Grammar.__init__");
    expect(rowSubject(lexer)).toBe("Lexer.__init__");
    expect(symbolSubject("src/store.ts::Store::constructor")).toBe("Store.constructor");
  });

  it("keeps every other name as it was", () => {
    expect(symbolSubject("src/render/markdown.py::render_block")).toBe("render_block");
    expect(symbolSubject("src/cli.py::Cli::serve")).toBe("serve");
    expect(symbolSubject("src/app/grammar.py::__module__")).toBe("module scope of grammar.py");
    // A constructor with no owner to name keeps its bare name.
    expect(symbolSubject("src/app/odd.py::__init__")).toBe("__init__");
    expect(symbolSubject("__init__")).toBe("__init__");
  });

  it("places a one-closure row at its closure's line", () => {
    const row = measuredRow({
      file_path: "src/store.ts",
      lines: [1, 120],
      label: "setState, a closure defined in createStoreImpl (line 66)",
      closure: { share: 0.99, line: 66, name: "setState" },
    });
    expect(rowLocation(row)).toBe("src/store.ts:66");
  });

  it("places other rows at their function's first line", () => {
    const base = { file_path: "src/store.ts", lines: [1, 120] };
    expect(rowLocation(measuredRow(base))).toBe("src/store.ts:1");
    // Several closures have no one line to point at.
    expect(rowLocation(measuredRow({ ...base, closure: { share: 0.7, several: true } }))).toBe("src/store.ts:1");
    // A closure the server could not place keeps the function's line.
    expect(rowLocation(measuredRow({ ...base, closure: { share: 0.9, name: "setState" } }))).toBe("src/store.ts:1");
    expect(rowLocation(measuredRow({ ...base, lines: null }))).toBe("src/store.ts");
  });
});
