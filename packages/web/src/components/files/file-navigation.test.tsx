// @vitest-environment jsdom
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { FilePageHost } from "./file-page-host";
import { FilesExplorer } from "./files-explorer";

const replace = vi.fn();
const pathname = "/repos/demo/files/example%20file.ts";
vi.mock("next/navigation", () => ({
  usePathname: () => pathname,
  useSearchParams: () => new URLSearchParams("line=7"),
  useRouter: () => ({ replace }),
}));
vi.mock("swr", () => ({
  default: () => ({
    data: {
      files: [{ file_path: "example file.ts", language: "typescript", pagerank_pct: 50, loc: 10 }],
      languages: [{ language: "typescript", count: 1 }],
    },
  }),
}));

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
  replace.mockClear();
});

it.each(["", "/preview"])("keeps file links and tabs under basePath '%s'", (basePath) => {
  vi.stubEnv("__NEXT_ROUTER_BASEPATH", basePath);
  vi.stubGlobal("ResizeObserver", class {
    observe() {}
    disconnect() {}
  });
  const { container } = render(<FilesExplorer repoId="demo" />);
  expect(container.querySelector("svg a")?.getAttribute("href")).toBe(basePath + pathname);
  expect(container.querySelector("a:not(svg a)")?.getAttribute("href")).toBe(basePath + pathname);

  render(
    <FilePageHost
      header={null}
      tabs={[
        { id: "overview", label: "Overview", blurb: "" },
        { id: "history", label: "History", blurb: "" },
        { id: "health", label: "Health", blurb: "" },
      ]}
      panels={{}}
      refetchTabs={["health"]}
    />,
  );
  fireEvent.click(screen.getByRole("tab", { name: "History" }));
  expect(location.pathname + location.search).toBe(`${basePath}${pathname}?line=7&tab=history`);
  fireEvent.click(screen.getByRole("tab", { name: "Overview" }));
  expect(location.pathname + location.search).toBe(`${basePath}${pathname}?line=7`);
  fireEvent.click(screen.getByRole("tab", { name: "Health" }));
  expect(replace).toHaveBeenCalledWith(`${pathname}?line=7&tab=health`, { scroll: false });
});
