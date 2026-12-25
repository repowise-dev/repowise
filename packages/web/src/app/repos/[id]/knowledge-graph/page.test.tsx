// @vitest-environment jsdom
import { Suspense } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { RunView } from "@repowise-dev/types/workspace";
import KnowledgeGraphPage from "./page";

const at = vi.hoisted(() => ({ query: "", run: null as unknown, loading: false, replace: vi.fn(), push: vi.fn(), zoomMap: vi.fn() }));
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(at.query),
  useRouter: () => ({ push: at.push, replace: at.replace }),
}));
vi.mock("next-intl", () => ({ useTranslations: () => (key: string) => key }));
vi.mock("@/lib/hooks/use-workspace", () => ({ useRepoRunView: () => ({ data: at.run, isLoading: at.loading }) }));
vi.mock("@/lib/hooks/use-graph", () => ({ useZoomMap: at.zoomMap }));
vi.mock("./code-map", () => ({ CodeMap: ({ switcher }: { switcher?: React.ReactNode }) => <div>code map{switcher}</div> }));
vi.mock("./services-view", () => ({ ServicesView: ({ switcher }: { switcher: React.ReactNode }) => <div>services{switcher}</div> }));

const run = (show: boolean, offer = show) => ({ available: true, services_first: { show, offer, why: "", running: 5, connections: 9 } }) as unknown as RunView;

async function open(query = "") {
  at.query = query;
  await act(async () => {
    render(
      <Suspense>
        <KnowledgeGraphPage params={Promise.resolve({ id: "r1" })} />
      </Suspense>,
    );
  });
}

describe("the Knowledge Graph's first view", () => {
  beforeEach(() => {
    at.run = null;
    at.loading = false;
    at.zoomMap.mockClear();
    at.replace.mockClear();
    at.push.mockClear();
  });

  it("opens on the services when the server says to, with a way to the code", async () => {
    at.run = run(true);
    await open();
    // Loaded on its own, so that a repository without it does not pay for it.
    expect(await screen.findByText("services")).toBeTruthy();
    expect(screen.getByRole("radio", { name: "viewCode" })).toBeTruthy();
  });

  it("shows its title at once, and asks for the code graph too when the run view takes long", async () => {
    at.loading = true;
    await open();
    expect(screen.getByRole("heading", { name: "title" })).toBeTruthy();
    expect(at.zoomMap).not.toHaveBeenCalledWith("r1");
    await waitFor(() => expect(at.zoomMap).toHaveBeenCalledWith("r1"));
  });

  // The counts are high on purpose: the page must not judge them itself.
  it("opens on the code when the server says no, and offers no switch", async () => {
    at.run = run(false);
    await open();
    expect(screen.getByText("code map")).toBeTruthy();
    expect(screen.queryByRole("radio")).toBeNull();
  });

  it.each([[null], [{ available: false, reason: "not built" }]])("opens on the code without a run view: %j", async (data) => {
    at.run = data;
    await open();
    expect(screen.getByText("code map")).toBeTruthy();
    expect(screen.queryByRole("radio")).toBeNull();
  });

  it("stays on the code after the place a link named is cleared", async () => {
    at.run = run(true);
    await open("focus=zm:F:a.py");
    expect(at.replace.mock.calls[0]![0]).toContain("view=code");
  });

  it("opens on the code with a way to the services when the server only offers them", async () => {
    at.run = run(false, true);
    await open();
    expect(screen.getByText("code map")).toBeTruthy();
    fireEvent.click(screen.getByRole("radio", { name: "viewServices" }));
    expect(at.push.mock.calls[0]![0]).toContain("view=services");
  });

  it("goes back to the code of a repository that opens on it", async () => {
    at.run = run(false, true);
    await open("view=services&node=app:1");
    expect(await screen.findByText("services")).toBeTruthy();
    fireEvent.click(screen.getByRole("radio", { name: "viewCode" }));
    expect(at.push.mock.calls[0]![0]).not.toContain("?");
  });

  it("opens a link to a part on the services, and names that view for when it is cleared", async () => {
    at.run = run(false, true);
    await open("node=app:1");
    expect(await screen.findByText("services")).toBeTruthy();
    expect(at.replace.mock.calls[0]![0]).toContain("view=services");
  });

  it.each(["view=services", "node=app:1"])("opens %s on the code when there are no services to see", async (query) => {
    at.run = run(false);
    await open(query);
    expect(screen.getByText("code map")).toBeTruthy();
    expect(screen.queryByRole("radio")).toBeNull();
    expect(at.replace).not.toHaveBeenCalled();
  });

  it("keeps the place when the view that is open is clicked again", async () => {
    at.run = run(true);
    await open("view=code&focus=zm:F:a.py");
    fireEvent.click(screen.getByRole("radio", { name: "viewCode" }));
    expect(at.push).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("radio", { name: "viewServices" }));
    expect(at.push).toHaveBeenCalledTimes(1);
  });

  it("opens a link to a place in the code on the code, without waiting", async () => {
    at.loading = true;
    await open("focus=zm:F:a.py");
    expect(screen.getByText("code map")).toBeTruthy();
  });
});
