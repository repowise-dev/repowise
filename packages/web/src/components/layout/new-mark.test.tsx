// @vitest-environment jsdom

import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { SWRConfig } from "swr";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { RepoResponse } from "@/lib/api/types";

const mocks = vi.hoisted(() => ({
  pathname: "/repos/r1/files",
  meta: {
    server_version: "0.66.0",
    highlights: [{ id: "a", title: "A", blurb: "", href: "/repos/:id/docs" }],
  },
}));

vi.mock("next/navigation", () => ({ usePathname: () => mocks.pathname }));
vi.mock("@/lib/api/setup", () => ({ getRepoSetup: () => new Promise(() => {}) }));
vi.mock("@/lib/hooks/use-meta-version", () => ({ useMetaVersion: () => ({ meta: mocks.meta }) }));
vi.mock("@/components/repos/add-repo-dialog", () => ({ AddRepoDialog: () => null }));
vi.mock("./feedback-button", () => ({ FeedbackButton: () => null }));
vi.mock("./version-footer", () => ({ VersionFooter: () => null }));
vi.mock("./language-switcher", () => ({ LanguageSwitcher: () => null }));
vi.mock("./whats-new-modal", () => ({ WhatsNewModal: () => null }));

import { TooltipProvider } from "@repowise-dev/ui/ui/tooltip";
import { MobileNav } from "./mobile-nav";
import { ReleaseMoment } from "./release-moment";
import { Sidebar } from "./sidebar";

const repos = [{ id: "r1", name: "orbit-api", workspace_status: "indexed" } as unknown as RepoResponse];
const app = (nav: React.ReactElement) => (
  <SWRConfig value={{ provider: () => new Map() }}>
    <TooltipProvider>
      {nav}
      <ReleaseMoment />
    </TooltipProvider>
  </SWRConfig>
);
const marks = () => screen.queryAllByRole("link", { name: /, New$/ }).map((a) => a.getAttribute("href"));

beforeEach(() => {
  mocks.pathname = "/repos/r1/files";
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("repowise:last-seen-server-version", "0.65.0");
});
afterEach(cleanup);

it("marks the highlighted page in the sidebar until it is opened", () => {
  const { rerender } = render(app(<Sidebar repos={repos} />));
  expect(marks()).toEqual(["/repos/r1/docs"]);
  mocks.pathname = "/repos/r1/docs";
  act(() => rerender(app(<Sidebar repos={repos} />)));
  expect(marks()).toEqual([]);
});

it("keeps the word in the collapsed rail's link name", () => {
  render(app(<Sidebar repos={repos} />));
  fireEvent.click(screen.getByRole("button", { name: "Collapse sidebar" }));
  expect(marks()).toEqual(["/repos/r1/docs"]);
});

it("marks it in the mobile sheet", () => {
  render(app(<MobileNav repos={repos} />));
  fireEvent.click(screen.getByRole("button", { name: "Open navigation menu" }));
  expect(marks()).toEqual(["/repos/r1/docs"]);
});

it("does not mark the page the upgrade was first seen on", () => {
  mocks.pathname = "/repos/r1/docs";
  render(app(<Sidebar repos={repos} />));
  expect(marks()).toEqual([]);
});
