// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest";
import { FilePageHost } from "./file-page-host";

const router = vi.hoisted(() => ({ replace: vi.fn() }));
vi.mock("next/navigation", () => ({
  useRouter: () => router,
  usePathname: () => window.location.pathname.slice("/dashboard".length),
  useSearchParams: () => new URLSearchParams(window.location.search),
}));

describe("file tab URLs", () => {
  beforeEach(() => {
    router.replace.mockClear();
    window.history.replaceState(null, "", "/dashboard/repos/1/files/docs/Guide.MD");
  });

  it("keeps the prefix and an explicit Overview on Markdown reload", () => {
    const host = FilePageHost({ repositoryMarkdown: true, header: null, tabs: [], panels: {}, initialTab: "doc" });
    host.props.onTabChange("overview");
    expect(window.location.pathname).toBe("/dashboard/repos/1/files/docs/Guide.MD");
    expect(window.location.search).toBe("?tab=overview");
    expect(router.replace).not.toHaveBeenCalled();
  });

  it("loads deferred Markdown on the current path even during hydration", () => {
    const replace = vi.fn();
    const host = FilePageHost({ repositoryMarkdown: true, header: null, tabs: [], panels: {}, refetchTabs: ["doc"] });
    vi.stubGlobal("window", { location: { replace } });
    try {
      host.props.onTabChange("doc");
      expect(replace).toHaveBeenCalledWith("?tab=doc");
      expect(router.replace).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("uses the router for a Markdown file backed by a generated wiki", () => {
    const host = FilePageHost({
      repositoryMarkdown: false, header: null, tabs: [], panels: {}, refetchTabs: ["doc"],
    });
    host.props.onTabChange("doc");
    expect(router.replace).toHaveBeenCalledWith("/repos/1/files/docs/Guide.MD?tab=doc", {
      scroll: false,
    });
  });

  it("uses the app path for a deferred wiki request on code files", () => {
    window.history.replaceState(null, "", "/dashboard/repos/1/files/app.py");
    const host = FilePageHost({ repositoryMarkdown: false, header: null, tabs: [], panels: {}, refetchTabs: ["doc"] });
    host.props.onTabChange("doc");
    expect(router.replace).toHaveBeenCalledWith("/repos/1/files/app.py?tab=doc", {
      scroll: false,
    });
  });

  it("still drops the Overview parameter on code files and keeps the line", () => {
    window.history.replaceState(null, "", "/dashboard/repos/1/files/app.py?tab=health&line=2");
    const host = FilePageHost({ repositoryMarkdown: false, header: null, tabs: [], panels: {} });
    host.props.onTabChange("overview");
    expect(window.location.search).toBe("?line=2");
  });
});
