import { cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeAll, describe, expect, it, vi } from "vitest";
import type { ErrorGroup, ErrorRun, ErrorsResponse } from "@repowise-dev/types/runtime-evidence";

import { PerformanceView } from "../../src/health/performance-view";
import { buildErrorGroupPrompt } from "../../src/health/ai-prompts/error-group-prompt";
import { buildConnectEvidencePrompt } from "../../src/health/ai-prompts/setup-prompt";
import { errorTestsText, unplacedText } from "../../src/health/performance/errors";
import { adapter } from "./fixtures/performance";
import { evidenceAdapter, NOTHING_MEASURED } from "./fixtures/runtime-evidence";

configure({ asyncUtilTimeout: 5000 });
beforeAll(async () => {
  await import("../../src/health/performance/drawer");
  await import("../../src/health/ai-prompt-modal");
});

const SHA = "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b";
const LOGIN = "app/auth.py::login";
const SERVE = "app/api/users.py::get_user";

const RUN: ErrorRun = {
  run_id: "e1",
  workload: "sentry:sentry.io/acme/api",
  environment: "production",
  window: { start: "2026-12-05T00:00:00Z", end: "2026-12-06T00:00:00Z" },
  measured_at: "2026-12-06T00:00:00Z",
  groups: 3,
  placed: 1,
  unplaced: { changed_since_release: 1, release_unknown: 1 },
};

function group(overrides: Partial<ErrorGroup> = {}): ErrorGroup {
  return {
    run_id: "e1",
    group_key: "g1",
    type: "KeyError",
    handled: false,
    level: "error",
    status: "unresolved",
    count: 812,
    users: 97,
    first_seen: null,
    last_seen: null,
    seen_scope: "window",
    sample_event: null,
    sample_commit: SHA,
    method: "GET",
    route: "/api/users/{id}",
    handler: SERVE,
    raised_in: LOGIN,
    raised_line: 23,
    raised_reason: null,
    on_stack: [SERVE],
    tests: ["tests/test_auth.py::test_login"],
    tests_basis: "per_test_map",
    ...overrides,
  };
}

const UNPLACED = [
  group({
    group_key: "g2",
    type: "TimeoutError",
    users: 4,
    count: 40,
    raised_in: null,
    raised_line: null,
    raised_reason: "changed_since_release",
    handler: null,
    on_stack: [],
    tests: null,
    tests_basis: null,
  }),
  group({
    group_key: "g3",
    type: "ValueError",
    users: null,
    count: 7,
    raised_in: null,
    raised_line: null,
    raised_reason: "release_unknown",
    sample_commit: null,
    method: null,
    route: null,
    handler: null,
    on_stack: [],
    tests: null,
    tests_basis: null,
  }),
];

const STORED: ErrorsResponse = {
  status: "stored",
  runs: [RUN],
  groups: [group(), ...UNPLACED],
  total: 3,
};

function view(errors: ErrorsResponse | null) {
  const evidence = evidenceAdapter();
  const getErrorGroups = vi.fn(async () => errors!);
  return {
    getErrorGroups,
    a: adapter({ ...evidence, ...(errors ? { getErrorGroups } : {}) }),
  };
}

const errorsList = () => screen.findByRole("list", { name: "Production errors" });

describe("Production errors section", () => {
  it("lists a placed group with its counts, route, function, release and tests", async () => {
    const { a, getErrorGroups } = view(STORED);
    render(<PerformanceView adapter={a} />);
    const rows = within(await errorsList()).getAllByRole("listitem");
    expect(getErrorGroups).toHaveBeenCalledWith({ limit: 50 });
    expect(rows).toHaveLength(3);
    const first = rows[0]!;
    expect(within(first).getByText("KeyError")).toBeTruthy();
    expect(within(first).getByText("GET /api/users/{id}")).toBeTruthy();
    expect(within(first).getByText("812 events")).toBeTruthy();
    expect(within(first).getByText("97 users")).toBeTruthy();
    expect(within(first).getByRole("link", { name: "login" }).getAttribute("href")).toBe(
      `/symbols/${LOGIN}`,
    );
    expect(within(first).getByText("sample at 1a2b3c4")).toBeTruthy();
    expect(within(first).getByText("1 test")).toBeTruthy();
    expect(within(first).getByText("handler get_user")).toBeTruthy();
    expect(within(first).getByText("unhandled")).toBeTruthy();
    // The run's line names the window and how many groups place a function.
    expect(
      screen.getByText(
        "sentry:sentry.io/acme/api · production · Dec 5 to Dec 6, 2026 · 3 groups, 1 placed on a function",
      ),
    ).toBeTruthy();
  });

  it("says in plain words why an unplaced group names no function", async () => {
    const { a } = view(STORED);
    render(<PerformanceView adapter={a} />);
    const [, changed, noRelease] = within(await errorsList()).getAllByRole("listitem");
    expect(within(changed!).getByText(/no function named: changed since this release/)).toBeTruthy();
    expect(within(changed!).queryByText(/test/)).toBeNull();
    expect(within(noRelease!).getByText(/no function named: release not set/)).toBeTruthy();
    // Said once: the reason already names the missing release.
    expect(within(noRelease!).getAllByText(/release not set/)).toHaveLength(1);
    // Unknown users are left out, never shown as zero.
    expect(within(noRelease!).queryByText(/user/)).toBeNull();
    expect(screen.getByText(/set the error SDK's release to the deployed commit SHA/)).toBeTruthy();
  });

  it("says a stored window with no errors recorded none", async () => {
    const { a } = view({ ...STORED, runs: [{ ...RUN, groups: 0, placed: 0, unplaced: {} }], groups: [], total: 0 });
    render(<PerformanceView adapter={a} />);
    expect(await screen.findByText("No errors recorded in this window.")).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Production errors" })).toBeNull();
  });

  it("shows the preview, then every listed group, and names what the read left out", async () => {
    const many = Array.from({ length: 12 }, (_, i) => group({ group_key: `k${i}`, count: 100 - i }));
    const { a } = view({ ...STORED, groups: many, total: 30 });
    render(<PerformanceView adapter={a} />);
    expect(within(await errorsList()).getAllByRole("listitem")).toHaveLength(10);
    expect(screen.getByText(/Showing 10 of 30 groups/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show all 12" }));
    expect(within(await errorsList()).getAllByRole("listitem")).toHaveLength(12);
    expect(screen.getByText(/Showing 12 of 30 groups/)).toBeTruthy();
  });

  it("names each row's workload when more than one error run is listed", async () => {
    const otel: ErrorRun = { ...RUN, run_id: "e2", workload: "otel:checkout", groups: 1, placed: 1, unplaced: {} };
    const { a } = view({
      ...STORED,
      runs: [RUN, otel],
      groups: [group(), group({ run_id: "e2", group_key: "o1", users: 3 })],
      total: 4,
    });
    render(<PerformanceView adapter={a} />);
    const [first, second] = within(await errorsList()).getAllByRole("listitem");
    expect(within(first!).getByText("sentry:sentry.io/acme/api")).toBeTruthy();
    expect(within(second!).getByText("otel:checkout")).toBeTruthy();
  });

  it("names the environment when one workload has runs in two", async () => {
    const staging: ErrorRun = { ...RUN, run_id: "e3", environment: "staging", groups: 1, placed: 1, unplaced: {} };
    const { a } = view({
      ...STORED,
      runs: [RUN, staging],
      groups: [group(), group({ run_id: "e3", group_key: "s1", users: 50 })],
      total: 4,
    });
    render(<PerformanceView adapter={a} />);
    const [first, second] = within(await errorsList()).getAllByRole("listitem");
    expect(within(first!).getByText("sentry:sentry.io/acme/api (production)")).toBeTruthy();
    expect(within(second!).getByText("sentry:sentry.io/acme/api (staging)")).toBeTruthy();
  });

  it("lists three run lines, the rest behind a control, and names a one-day window once", async () => {
    const day = { start: "2026-12-08T04:00:00Z", end: "2026-12-08T05:00:00Z" };
    const runs = Array.from({ length: 5 }, (_, i) => ({ ...RUN, run_id: `r${i}`, workload: `otel:svc${i}`, window: day }));
    const { a } = view({ ...STORED, runs, groups: [group({ run_id: "r0" })], total: 1 });
    render(<PerformanceView adapter={a} />);
    await errorsList();
    expect(screen.getByText(/^otel:svc0 · production · Dec 8, 2026 · 3 groups/)).toBeTruthy();
    expect(screen.queryByText(/^otel:svc3 /)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "2 more workloads" }));
    expect(screen.getByText(/^otel:svc4 /)).toBeTruthy();
  });

  it("renders the page exactly as before when no error run is stored", async () => {
    const before = view(null);
    const { container: plain } = render(<PerformanceView adapter={before.a} />);
    await screen.findByRole("list", { name: "Measured in cli build" });
    // React's useId counter runs on across renders; only the ids differ by it.
    const ids = (html: string) => html.replace(/_r_[0-9a-z]+_/g, "_r_");
    const html = ids(plain.innerHTML);
    cleanup();

    const after = view({ status: "no_error_runs", runs: [], groups: [], total: 0 });
    const { container } = render(<PerformanceView adapter={after.a} />);
    await screen.findByRole("list", { name: "Measured in cli build" });
    await waitFor(() => expect(after.getErrorGroups).toHaveBeenCalled());
    expect(ids(container.innerHTML)).toBe(html);
    expect(screen.queryByText("Production errors")).toBeNull();
  });
});

describe("Connecting an error tracker", () => {
  const CONNECTED = { connected: true, found: [] };
  const LINE = /The code reports errors to Sentry, and no production error is stored/;

  it("asks for the tracker the code reports to, with the connect-evidence prompt", async () => {
    const writeText = vi.fn(async () => undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    const { a, getErrorGroups } = view({ status: "no_error_runs", runs: [], groups: [], total: 0 });
    render(<PerformanceView adapter={a} runtimeEvidence={{ ...CONNECTED, errorsTracker: "Sentry" }} />);
    expect(await screen.findByText(LINE)).toBeTruthy();
    expect(getErrorGroups).toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Copy prompt for your agent" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(buildConnectEvidencePrompt()));
    expect(screen.queryByRole("heading", { name: "Production errors" })).toBeNull();
  });

  it("shows the line when it is the only runtime evidence to show", async () => {
    const getErrorGroups = vi.fn(async () => ({ status: "no_error_runs", runs: [], groups: [], total: 0 }) as never);
    const a = adapter({
      getMeasured: vi.fn(async () => NOTHING_MEASURED),
      listEvidenceRuns: vi.fn(async () => ({ runs: [] }) as never),
      getErrorGroups,
    });
    render(<PerformanceView adapter={a} runtimeEvidence={{ ...CONNECTED, errorsTracker: "Sentry" }} />);
    expect(await screen.findByText(LINE)).toBeTruthy();
  });

  it("says nothing when the errors read fails, so it never claims none is stored", async () => {
    const getErrorGroups = vi.fn(async () => {
      throw new Error("offline");
    });
    const a = adapter({ ...evidenceAdapter(), getErrorGroups });
    render(<PerformanceView adapter={a} runtimeEvidence={{ ...CONNECTED, errorsTracker: "Sentry" }} />);
    await screen.findByRole("list", { name: "Measured in cli build" });
    await waitFor(() => expect(getErrorGroups).toHaveBeenCalled());
    expect(screen.queryByText(LINE)).toBeNull();
  });

  it("says nothing once an error run is stored", async () => {
    const { a } = view(STORED);
    render(<PerformanceView adapter={a} runtimeEvidence={{ ...CONNECTED, errorsTracker: "Sentry" }} />);
    await errorsList();
    expect(screen.queryByText(LINE)).toBeNull();
  });

  it("renders the page exactly as before when no tracker is named", async () => {
    const before = view({ status: "no_error_runs", runs: [], groups: [], total: 0 });
    const { container: plain } = render(
      <PerformanceView adapter={before.a} runtimeEvidence={CONNECTED} />,
    );
    await screen.findByRole("list", { name: "Measured in cli build" });
    await waitFor(() => expect(before.getErrorGroups).toHaveBeenCalled());
    const ids = (html: string) => html.replace(/_r_[0-9a-z]+_/g, "_r_");
    const html = ids(plain.innerHTML);
    cleanup();

    const after = view({ status: "no_error_runs", runs: [], groups: [], total: 0 });
    const { container } = render(
      <PerformanceView adapter={after.a} runtimeEvidence={{ ...CONNECTED, errorsTracker: null }} />,
    );
    await screen.findByRole("list", { name: "Measured in cli build" });
    await waitFor(() => expect(after.getErrorGroups).toHaveBeenCalled());
    expect(ids(container.innerHTML)).toBe(html);
  });
});

describe("error group words", () => {
  it("reads a capped test list as possibly more, and unknown as unknown", () => {
    const three = ["a", "b", "c"];
    expect(errorTestsText(group({ tests: three }))).toBe("3+ tests");
    expect(errorTestsText(group({ tests: [] }))).toBe("no tests found");
    expect(errorTestsText(group({ tests: null }))).toBe("tests unknown");
    expect(errorTestsText(group({ raised_in: null }))).toBeNull();
  });

  it("humanizes a reason it has no words for", () => {
    expect(unplacedText(group({ raised_in: null, raised_reason: "library" }))).toBe("library frame");
    expect(unplacedText(group({ raised_in: null, raised_reason: "second_signal_mismatch" }))).toBe(
      "second signal mismatch",
    );
    expect(unplacedText(group())).toBeNull();
  });
});

describe("buildErrorGroupPrompt", () => {
  it("asks why the route fails, with the window's counts and the sample's facts kept apart", () => {
    const text = buildErrorGroupPrompt({ group: group(), run: RUN });
    expect(text).toContain("## Why does `GET /api/users/{id}` fail with `KeyError` in production?");
    expect(text).toContain("812 events, 97 users over 2026-12-05 to 2026-12-06 in `production`");
    expect(text).toContain("Raised in: `app/auth.py::login`, line 23 at the sample's release.");
    expect(text).toContain("Route handler: `app/api/users.py::get_user`.");
    expect(text).toContain(`Sample release: \`${SHA}\`.`);
    expect(text).toContain("Tests that ran it: `tests/test_auth.py::test_login`");
    expect(text).toContain("one sample event's");
  });

  it("asks why a handled error is raised, never that its request failed", () => {
    const text = buildErrorGroupPrompt({ group: group({ handled: true }), run: RUN });
    expect(text).toContain("## Why does `GET /api/users/{id}` raise `KeyError` in production?");
  });

  it("names the reason when no function is placed, and the type when no route is known", () => {
    const text = buildErrorGroupPrompt({ group: UNPLACED[1]!, run: RUN, reason: "release not set" });
    expect(text).toContain("## Why is `ValueError` raised in production?");
    expect(text).toContain("Raised in: no function named (release not set).");
    expect(text).toContain("Sample release: not set");
    expect(text).not.toContain("users over");
  });
});
