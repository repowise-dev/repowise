// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest";
import { FilePageHost } from "./file-page-host";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn() }),
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));

describe("file tab URLs", () => {
  beforeEach(() => {
    window.history.replaceState(null, "", "/repos/1/files/docs/Guide.MD?line=2");
  });

  it("keeps an explicit Overview on Markdown so a reload stays there", () => {
    const host = FilePageHost({ repositoryMarkdown: true, header: null, tabs: [], panels: {} });
    host.props.onTabChange("overview");
    expect(window.location.search).toBe("?line=2&tab=overview");
  });

  it("still drops the Overview parameter on other files", () => {
    const host = FilePageHost({ header: null, tabs: [], panels: {} });
    host.props.onTabChange("overview");
    expect(window.location.search).toBe("?line=2");
  });
});
