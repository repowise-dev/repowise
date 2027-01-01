// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { NextIntlClientProvider, createTranslator } from "next-intl";
import { afterEach, describe, expect, it, vi } from "vitest";
import messages from "../../../../messages/en.json";

const at = vi.hoisted(() => ({ report: {} as object, graph: null as object | null }));
vi.mock("@/lib/api/workspace", () => ({
  getWorkspaceSystemGraph: async () => at.graph,
  getWorkspaceArchitecture: async () => null,
  getWorkspaceConformance: async () => at.report,
}));
vi.mock("next-intl/server", () => ({
  getTranslations: async (namespace: string) => createTranslator({ locale: "en", namespace: namespace as never, messages: messages as never }),
}));

import ConformancePage from "./page";

/** The page with its async parts resolved, as a server sends it. */
async function resolved(node: unknown): Promise<unknown> {
  if (Array.isArray(node)) return Promise.all(node.map(resolved));
  const el = node as { type?: unknown; props?: Record<string, unknown> } | null;
  if (!el || typeof el !== "object" || !("props" in el)) return node;
  if (typeof el.type === "function" && el.type.constructor.name === "AsyncFunction") return resolved(await (el.type as (p: unknown) => Promise<unknown>)(el.props));
  const children = await resolved(el.props?.children);
  return { ...el, props: { ...el.props, children } };
}

async function show(report: object) {
  at.report = { generated_at: "t", rules_evaluated: 2, violations: [], cycles: [], ...report };
  const page = (await resolved(await ConformancePage())) as React.ReactElement;
  render(
    <NextIntlClientProvider locale="en" messages={messages}>
      {page}
    </NextIntlClientProvider>,
  );
}

describe("the cycles on the Conformance page", () => {
  const cycles = [{ nodes: ["shop::src/Catalog.API", "shop::src/Basket.API"], edge_ids: [], length: 2 }];
  afterEach(() => {
    cleanup();
    at.graph = null;
  });

  it("names the services, not their ids", async () => {
    at.graph = {
      nodes: [
        { id: "shop::src/Catalog.API", name: "catalog", repo: "shop", kind: "service" },
        { id: "shop::src/Basket.API", name: "Basket.API", repo: "shop", kind: "service" },
      ],
      edges: [],
    };
    await show({ cycles });
    expect(screen.getByText("catalog → Basket.API → catalog")).toBeTruthy();
  });

  it("falls back to the id when the graph is not there", async () => {
    await show({ cycles });
    expect(screen.getByText("shop::src/Catalog.API → shop::src/Basket.API → shop::src/Catalog.API")).toBeTruthy();
  });
});

const CLEAN = "Every dependency in the graph is allowed by the rules you declared.";

describe("the Conformance page over rules nothing breaks", () => {
  afterEach(cleanup);

  it("is a clean result when every name matches", async () => {
    await show({ empty_matchers: [], renamed_matchers: [] });
    expect(screen.getByText(CLEAN)).toBeTruthy();
  });

  it("is none when a rule matches no service", async () => {
    await show({ empty_matchers: [{ where: "Rule a !-> b", matcher: "b" }] });
    expect(screen.queryByText(CLEAN)).toBeNull();
    expect(screen.getByText(/1 rule matches no service, so it has no effect\./)).toBeTruthy();
  });

  it("is none when a repository was not read", async () => {
    await show({ empty_matchers: [], matchers_not_checked: "the last workspace update did not read b" });
    expect(screen.queryByText(CLEAN)).toBeNull();
    expect(screen.getByText(/Not every name in the rules could be checked\./)).toBeTruthy();
  });
});
