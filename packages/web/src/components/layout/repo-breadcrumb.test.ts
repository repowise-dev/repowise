// @vitest-environment jsdom

import { createElement } from "react";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import enMessages from "../../../messages/en.json";
import zhMessages from "../../../messages/zh-CN.json";
import {
  SEGMENT_MESSAGE_KEYS,
  getRepoBreadcrumbSegmentLabel,
  getRepoBreadcrumbSegmentMessageKey,
} from "./repo-breadcrumb-label";
import { RepoBreadcrumb } from "./repo-breadcrumb";
import { showsRouteBreadcrumb } from "./repo-breadcrumb-route";

const navigation = vi.hoisted(() => ({ pathname: "/" }));

vi.mock("next/navigation", () => ({
  usePathname: () => navigation.pathname,
  useRouter: () => ({ refresh: vi.fn(), push: vi.fn(), replace: vi.fn() }),
}));
vi.mock("next/link", () => ({
  default: ({ children, href }: { children: unknown; href: string }) =>
    createElement("a", { href }, children as never),
}));

const DECISION_ID = "46dfd4ef732f0f8f94b68b22407bc9b2";

afterEach(cleanup);

describe("getRepoBreadcrumbSegmentLabel", () => {
  it("keeps configured route segment labels", () => {
    expect(getRepoBreadcrumbSegmentLabel("dead-code")).toBe("Dead Code");
    expect(getRepoBreadcrumbSegmentLabel("knowledge-graph")).toBe("Knowledge Graph");
    expect(getRepoBreadcrumbSegmentLabel("zoom")).toBe("Zoom Map");
  });

  it("decodes dynamic path segments for display", () => {
    expect(getRepoBreadcrumbSegmentLabel("name%40example.com")).toBe("name@example.com");
    expect(getRepoBreadcrumbSegmentLabel("name%3Ajane%20doe")).toBe("name:jane doe");
  });

  it("falls back to the raw segment for malformed escapes", () => {
    expect(getRepoBreadcrumbSegmentLabel("%E0%A4%A")).toBe("%E0%A4%A");
  });
});

describe("getRepoBreadcrumbSegmentMessageKey", () => {
  it("labels the segment under decisions as a decision, not its id", () => {
    expect(getRepoBreadcrumbSegmentMessageKey(["decisions", DECISION_ID], 1)).toBe("decision");
  });

  it("leaves an owners name to decode as before", () => {
    expect(getRepoBreadcrumbSegmentMessageKey(["owners", "alice%20smith"], 1)).toBeUndefined();
    expect(getRepoBreadcrumbSegmentLabel("alice%20smith")).toBe("alice smith");
  });

  it("keeps the decisions index segment on its own key", () => {
    expect(getRepoBreadcrumbSegmentMessageKey(["decisions"], 0)).toBe("decisions");
    expect(getRepoBreadcrumbSegmentMessageKey(["decisions", DECISION_ID], 0)).toBe("decisions");
  });

  it("gives no key to a segment after commits or files", () => {
    expect(getRepoBreadcrumbSegmentMessageKey(["commits", "abc123def456"], 1)).toBeUndefined();
    expect(getRepoBreadcrumbSegmentMessageKey(["files", "src%2Fapp.ts"], 1)).toBeUndefined();
  });

  it("only labels the segment directly under a leading decisions segment", () => {
    expect(getRepoBreadcrumbSegmentMessageKey(["decisions", DECISION_ID, "edit"], 2)).toBeUndefined();
  });

  it("still resolves configured segments when the previous segment is not decisions", () => {
    expect(getRepoBreadcrumbSegmentMessageKey(["overview", "dead-code"], 1)).toBe(SEGMENT_MESSAGE_KEYS["dead-code"]);
  });

  it("does not relabel a file named after a nested decisions directory", () => {
    const segments = [
      "files",
      "packages",
      "web",
      "src",
      "components",
      "decisions",
      "add-decision-button.tsx",
    ];
    expect(getRepoBreadcrumbSegmentMessageKey(segments, segments.length - 1)).toBeUndefined();
    expect(getRepoBreadcrumbSegmentLabel("add-decision-button.tsx")).toBe("add-decision-button.tsx");
  });
});

describe("breadcrumb.decision catalog entry", () => {
  it("exists in both catalogs", () => {
    expect(enMessages.breadcrumb.decision).toBe("Decision");
    expect(zhMessages.breadcrumb.decision).toBe("决策");
  });
});

describe("RepoBreadcrumb on a decision page", () => {
  it("shows Decision as the last crumb and keeps the decisions crumb href", () => {
    navigation.pathname = `/repos/r1/decisions/${DECISION_ID}`;
    const { container } = render(createElement(RepoBreadcrumb, { repoName: "orbit-api" }));

    const last = container.querySelector('[aria-current="location"]');
    expect(last?.textContent).toBe("Decision");
    expect(screen.queryByText(DECISION_ID)).toBeNull();
    expect(screen.getByRole("link", { name: "Decisions" }).getAttribute("href")).toBe("/repos/r1/decisions");
  });

  it("does not label a file under a nested decisions directory as Decision", () => {
    navigation.pathname =
      "/repos/r1/files/packages/web/src/components/decisions/add-decision-button.tsx";
    const { container } = render(createElement(RepoBreadcrumb, { repoName: "orbit-api" }));

    expect(container.querySelector('[aria-current="location"]')?.textContent).toBe(
      "add-decision-button.tsx",
    );
    expect(screen.queryByText("Decision")).toBeNull();
  });

  it("still shows a decoded owner name as the last crumb", () => {
    navigation.pathname = "/repos/r1/owners/alice%20smith";
    const { container } = render(createElement(RepoBreadcrumb, { repoName: "orbit-api" }));

    expect(container.querySelector('[aria-current="location"]')?.textContent).toBe("alice smith");
  });
});

describe("RepoBreadcrumb on a settings page", () => {
  it("names the tab by its title, not its slug", () => {
    navigation.pathname = "/repos/r1/settings/general";
    const { container } = render(createElement(RepoBreadcrumb, { repoName: "orbit-api" }));
    expect(container.querySelector('[aria-current="location"]')?.textContent).toBe("General");
  });

  it("reads Coverage on the Coverage tab, not the Tests page label", () => {
    navigation.pathname = "/repos/r1/settings/coverage";
    const { container } = render(createElement(RepoBreadcrumb, { repoName: "orbit-api" }));
    expect(container.querySelector('[aria-current="location"]')?.textContent).toBe("Coverage");
    expect(screen.getByRole("link", { name: "Settings" }).getAttribute("href")).toBe("/repos/r1/settings");
  });

  it("keeps the Tests label for the repository's Tests page", () => {
    navigation.pathname = "/repos/r1/coverage";
    const { container } = render(createElement(RepoBreadcrumb, { repoName: "orbit-api" }));
    expect(container.querySelector('[aria-current="location"]')?.textContent).toBe("Tests");
  });
});

describe("RepoBreadcrumb steps without a page", () => {
  const trail = (pathname: string) => {
    navigation.pathname = pathname;
    return render(createElement(RepoBreadcrumb, { repoName: "orbit-api" })).container;
  };

  it("does not link the modules index, which does not exist", () => {
    trail("/repos/r1/modules/core");
    expect(screen.getByText("Modules")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Modules" })).toBeNull();
  });

  it("links the files page but not a file's folders", () => {
    trail("/repos/r1/files/src/app.ts");
    expect(screen.getByRole("link", { name: "Files" }).getAttribute("href")).toBe("/repos/r1/files");
    expect(screen.queryByRole("link", { name: "src" })).toBeNull();
  });

  it("names doc freshness, refactoring, report and stats", () => {
    const last = (path: string) => {
      const text = trail(`/repos/r1/${path}`).querySelector('[aria-current="location"]')?.textContent;
      cleanup();
      return text;
    };
    expect(["docs/coverage", "refactoring", "report", "stats"].map(last)).toEqual([
      "Doc freshness",
      "Refactoring",
      "Report",
      "Stats",
    ]);
  });
});

describe("showsRouteBreadcrumb", () => {
  it("stands down on the docs reader, which draws its own trail", () => {
    expect(showsRouteBreadcrumb("/repos/abc/docs")).toBe(false);
    expect(showsRouteBreadcrumb("/repos/abc/docs/")).toBe(false);
  });

  it("still shows on ordinary pages under docs", () => {
    expect(showsRouteBreadcrumb("/repos/abc/docs/coverage")).toBe(true);
  });

  it("shows everywhere else", () => {
    expect(showsRouteBreadcrumb("/repos/abc")).toBe(true);
    expect(showsRouteBreadcrumb("/repos/abc/code-health")).toBe(true);
    expect(showsRouteBreadcrumb("/repos/abc/commits")).toBe(true);
  });

  it("is not fooled by a repo id that ends in the reader's segment", () => {
    expect(showsRouteBreadcrumb("/repos/my-docs/commits")).toBe(true);
    expect(showsRouteBreadcrumb("/repos/abc/docsearch")).toBe(true);
  });
});
