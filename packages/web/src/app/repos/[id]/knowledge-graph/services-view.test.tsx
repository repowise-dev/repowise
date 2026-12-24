// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import { describe, expect, it, vi } from "vitest";
import type { RunView } from "@repowise-dev/types/workspace";
import type { SystemPageCopy } from "@repowise-dev/ui/workspace/system-map";
import messages from "../../../../../messages/en.json";
import { ServicesView } from "./services-view";

const at = vi.hoisted(() => ({ repos: [] as { repo_id: string }[], workspace: true }));
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));
vi.mock("@/lib/api/workspace", () => ({ getWorkspace: async () => ({ is_workspace: at.workspace, repos: at.repos }) }));
vi.mock("@repowise-dev/ui/workspace/system-map", async (original) => ({
  ...(await original<object>()),
  SystemPage: ({ copy }: { copy: SystemPageCopy }) => <p>{`${copy.calledByNone} ${copy.kind("outside")}`}</p>,
}));

const run = { services_first: { show: true, why: "", running: 2, connections: 1 }, nodes: [], edges: [], notes: [] } as unknown as RunView;
const open = (repoId: string) =>
  render(
    <NextIntlClientProvider locale="en" messages={messages}>
      <ServicesView repoId={repoId} run={run} switcher={null} />
    </NextIntlClientProvider>,
  );

describe("the services of one repository", () => {
  it("sends a reader of a workspace member to the system map for the other callers", async () => {
    at.repos = [{ repo_id: "member" }];
    open("member");
    expect((await screen.findByRole("link", { name: "System map" })).getAttribute("href")).toBe("/workspace/system-map");
    expect(screen.getByText("No caller found in this repository. Outside this repository")).toBeTruthy();
  });

  it("does not name a system map to a repository outside the workspace", async () => {
    open("alone");
    await new Promise((done) => setTimeout(done, 0));
    expect(screen.queryByRole("link", { name: "System map" })).toBeNull();
  });
});
