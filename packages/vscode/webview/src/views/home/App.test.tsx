import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { HomeSummary } from "../../../../src/shared/webviewMessages";
import type { WebviewHost } from "../../runtime/rpc";
import { App } from "./App";

const SUMMARY: HomeSummary = {
  health: {
    hotspot: 5.1,
    average: 7.4,
    fileCount: 1280,
    openFindings: 42,
    band: "good",
    hotspotDelta: 0.3,
    history: [4.8, 4.9, 5.0, 5.1],
  },
  counts: { refactoringOpportunities: 12, decisions: 48 },
  freshness: {
    indexedCommit: "abc1234deadbeef",
    liveCommit: "abc1234deadbeef",
    stale: false,
    branch: "main",
    lastIndexedAt: "2026-07-01T10:00:00Z",
  },
};

function makeHost(summary: HomeSummary = SUMMARY, agentMissing: Promise<boolean> = Promise.resolve(false)) {
  const openView = vi.fn();
  const updateIndex = vi.fn();
  const setTheme = vi.fn();
  const copyText = vi.fn();
  let fireUpdateDone: () => void = () => {};
  const host = {
    api: {
      homeSummary: vi.fn(() => Promise.resolve(summary)),
      agentMissing: vi.fn(() => agentMissing),
    },
    openView,
    updateIndex,
    setTheme,
    copyText,
    onUpdateDone: (cb: () => void) => {
      fireUpdateDone = cb;
      return () => {};
    },
    onThemeChanged: () => () => {},
  } as unknown as WebviewHost;
  return { host, openView, updateIndex, setTheme, copyText, fireUpdateDone: () => fireUpdateDone() };
}

function renderApp(host: WebviewHost) {
  return render(
    <App
      host={host}
      repo={{ id: "r1", name: "demo-repo", headCommit: "abc1234", defaultBranch: "main" }}
      params={{}}
      refreshToken={0}
    />,
  );
}

afterEach(cleanup);

describe("Home sidebar", () => {
  it("renders the health ribbon, freshness, and live dashboard counts", async () => {
    const { host } = makeHost();
    renderApp(host);

    // Average health leads the ribbon; hotspot health sits beside it.
    expect(await screen.findByText("7.4")).toBeTruthy();
    expect(screen.getByText("Hotspot health")).toBeTruthy();
    expect(screen.getByText("5.1")).toBeTruthy();
    expect(screen.getByText("demo-repo")).toBeTruthy();
    expect(screen.getByText("Index up to date")).toBeTruthy();
    expect(screen.getByText("12 opportunities")).toBeTruthy();
    expect(screen.getByText("48 decision records")).toBeTruthy();
    expect(screen.getByText(/42 open findings/)).toBeTruthy();
  });

  it("opens the matching panel when a dashboard row is clicked", async () => {
    const { host, openView } = makeHost();
    renderApp(host);

    fireEvent.click(await screen.findByText("Code Health"));
    expect(openView).toHaveBeenCalledWith("health");

    fireEvent.click(screen.getByText("Review"));
    expect(openView).toHaveBeenCalledWith("risk");
  });

  it("leads with connecting an agent only while none is set up to read the index", async () => {
    const connected = makeHost();
    renderApp(connected.host);
    await screen.findByText("7.4");
    expect(screen.queryByText("Connect your agent")).toBeNull();
    cleanup();

    const { host, copyText } = makeHost(SUMMARY, Promise.resolve(true));
    renderApp(host);
    fireEvent.click(await screen.findByText("Connect your agent"));
    expect(copyText.mock.calls[0]?.[0]).toContain("repowise agents add");
  });

  it("flags a stale index and runs the update through the host", async () => {
    const { host, updateIndex, fireUpdateDone } = makeHost({
      ...SUMMARY,
      freshness: { ...SUMMARY.freshness, liveCommit: "fff9999aaaa", stale: true },
    });
    renderApp(host);

    expect(await screen.findByText("Index behind checkout")).toBeTruthy();
    expect(screen.getByText("abc1234 → fff9999")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /Update/ }));
    expect(updateIndex).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Updating index…")).toBeTruthy();

    // The host ack clears the spinner and refetches the summary.
    fireUpdateDone();
    expect(await screen.findByText(/Index/)).toBeTruthy();
    expect((host.api.homeSummary as ReturnType<typeof vi.fn>).mock.calls.length).toBeGreaterThan(1);
  });

  it("falls back to the average score when hotspot scoring is gated off", async () => {
    const { host } = makeHost({
      ...SUMMARY,
      health: { ...SUMMARY.health!, hotspot: null, hotspotDelta: null },
    });
    renderApp(host);

    expect(await screen.findByText("7.4")).toBeTruthy();
    expect(screen.getByText(/Average health/)).toBeTruthy();
  });

  it("pins the theme through the host and applies it locally", async () => {
    const { host, setTheme } = makeHost();
    renderApp(host);
    await screen.findByText("7.4");

    fireEvent.click(screen.getByTitle("Dark theme"));
    expect(setTheme).toHaveBeenCalledWith("dark");
    expect(document.documentElement.classList.contains("dark")).toBe(true);

    fireEvent.click(screen.getByTitle("Light theme"));
    expect(setTheme).toHaveBeenCalledWith("light");
    expect(document.documentElement.classList.contains("dark")).toBe(false);
  });

  it("opens the site through the host from the wordmark", async () => {
    const { host } = makeHost();
    const openExternal = vi.fn();
    (host as unknown as { openExternal: typeof openExternal }).openExternal = openExternal;
    renderApp(host);
    await screen.findByText("7.4");

    fireEvent.click(screen.getByTitle("repowise.dev"));
    expect(openExternal).toHaveBeenCalledWith("https://repowise.dev/?utm_source=vscode");
  });

  it("keeps the launcher usable when the summary fails", async () => {
    const host = {
      api: {
        homeSummary: () => Promise.reject(new Error("down")),
        agentMissing: () => Promise.reject(new Error("down")),
      },
      openView: vi.fn(),
      focusHome: vi.fn(),
      openNativeSettings: vi.fn(),
      updateIndex: vi.fn(),
      setTheme: vi.fn(),
      onUpdateDone: () => () => {},
      onThemeChanged: () => () => {},
    } as unknown as WebviewHost;
    renderApp(host);

    expect(await screen.findByText("Knowledge Graph")).toBeTruthy();
    expect(screen.getByText("Refactoring")).toBeTruthy();
    // findByText, not getByText: the launcher renders before the summary
    // promise rejection flushes, so on a slow runner the hero card can still
    // be in its loading skeleton when the launcher assertions pass.
    expect(await screen.findByText(/No health data yet/)).toBeTruthy();
  });
});
