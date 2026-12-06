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
    expect(getRepoBreadcrumbSegmentMessageKey(DECISION_ID, "decisions")).toBe("decision");
  });

  it("leaves an owners name to decode as before", () => {
    expect(getRepoBreadcrumbSegmentMessageKey("alice%20smith", "owners")).toBeUndefined();
    expect(getRepoBreadcrumbSegmentLabel("alice%20smith")).toBe("alice smith");
  });

  it("keeps the decisions index segment on its own key", () => {
    expect(getRepoBreadcrumbSegmentMessageKey("decisions")).toBe("decisions");
    expect(getRepoBreadcrumbSegmentMessageKey("decisions", undefined)).toBe("decisions");
    expect(getRepoBreadcrumbSegmentMessageKey("decisions", "repos")).toBe("decisions");
  });

  it("gives no key to a segment after commits or files", () => {
    expect(getRepoBreadcrumbSegmentMessageKey("abc123def456", "commits")).toBeUndefined();
    expect(getRepoBreadcrumbSegmentMessageKey("src%2Fapp.ts", "files")).toBeUndefined();
  });

  it("only looks at the immediate previous segment", () => {
    expect(getRepoBreadcrumbSegmentMessageKey("edit", DECISION_ID)).toBeUndefined();
    expect(getRepoBreadcrumbSegmentMessageKey("extra%20part", DECISION_ID)).toBeUndefined();
  });

  it("still resolves configured segments when the previous segment is not decisions", () => {
    expect(getRepoBreadcrumbSegmentMessageKey("dead-code", "overview")).toBe(SEGMENT_MESSAGE_KEYS["dead-code"]);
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

  it("still shows a decoded owner name as the last crumb", () => {
    navigation.pathname = "/repos/r1/owners/alice%20smith";
    const { container } = render(createElement(RepoBreadcrumb, { repoName: "orbit-api" }));

    expect(container.querySelector('[aria-current="location"]')?.textContent).toBe("alice smith");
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
