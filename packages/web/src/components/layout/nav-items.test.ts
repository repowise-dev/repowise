import { describe, expect, it } from "vitest";
import {
  GLOBAL_NAV,
  WORKSPACE_NAV,
  isSidebarItemActive,
  repoNavGroups,
  repoNavItems,
  viewIdFor,
} from "./nav-items";
import en from "../../../messages/en.json";
import zh from "../../../messages/zh-CN.json";

describe("repoNavGroups", () => {
  const groups = repoNavGroups("r1");

  it("groups the repo pages by the question a reader brings", () => {
    expect(groups.map((g) => [g.id, g.items.map((i) => i.label)])).toEqual([
      ["start", ["Overview", "Chat", "Review"]],
      ["understand", ["Docs", "Architecture", "Knowledge Graph", "Files"]],
      ["quality", ["Code Health", "Refactoring", "Production", "Tests", "Security"]],
      ["people", ["Ownership", "Commits", "Decisions"]],
      ["settings", ["Stats", "Usage & savings", "Settings"]],
    ]);
  });

  it("labels every group but the first, with unique ids", () => {
    expect(groups.filter((g) => !g.label).map((g) => g.id)).toEqual(["start"]);
    expect(new Set(groups.map((g) => g.id)).size).toBe(groups.length);
  });

  it("has a message for every label in both catalogs", () => {
    const keys = [
      ...repoNavItems("r1").map((i) => i.labelKey),
      ...groups.flatMap((g) => (g.labelKey ? [g.labelKey] : [])),
    ];
    for (const nav of [en.nav, zh.nav] as Record<string, string>[]) {
      expect(keys.filter((k) => !nav[k])).toEqual([]);
    }
  });

  it("links Tests and Security to their own pages", () => {
    const hrefs = repoNavItems("r1").map((i) => i.href);
    expect(hrefs).toContain("/repos/r1/tests");
    expect(hrefs).toContain("/repos/r1/security");
  });
});

describe("viewIdFor", () => {
  it("names the nav entry a path sits under, never the repo or the path", () => {
    expect(viewIdFor("/")).toBe("global.dashboard");
    expect(viewIdFor("/settings/privacy")).toBe("global.settings");
    expect(viewIdFor("/workspace")).toBe("workspace.overview");
    expect(viewIdFor("/workspace/contracts/detail")).toBe("workspace.contracts");
    expect(viewIdFor("/repos/secret-repo/code-health/trend")).toBe("repo.codeHealth");
    expect(viewIdFor("/repos/secret-repo/files/src/secret.py")).toBe("repo.files");
    expect(viewIdFor("/repos/secret-repo/production")).toBe("repo.production");
    expect(viewIdFor("/repos/secret-repo/settings")).toBe("repo.settings");
    expect(viewIdFor("/repos/secret-repo/settings/agents")).toBe("repo.settings");
  });

  it("gives the Setup and Plugins tabs a view of their own", () => {
    expect(viewIdFor("/repos/secret-repo/settings/setup")).toBe("repo.setup");
    expect(viewIdFor("/repos/secret-repo/settings/plugins")).toBe("repo.plugins");
    expect(viewIdFor("/repos/secret-repo/settings/setupx")).toBe("repo.settings");
    expect(viewIdFor("/settings/setup")).toBe("global.settings");
  });

  it("reports nothing off the nav", () => {
    expect(viewIdFor("/repos/r1")).toBeNull();
    expect(viewIdFor("/repos/r1/zoom")).toBeNull();
    expect(viewIdFor("/nowhere")).toBeNull();
  });
});

describe("isSidebarItemActive", () => {
  const globalSettings = GLOBAL_NAV.find((i) => i.labelKey === "settings")!;
  const repoSettings = repoNavItems("r1").find((i) => i.labelKey === "settings")!;

  it("leaves Settings unmarked while the Setup entry's page is open", () => {
    expect(isSidebarItemActive(globalSettings, "/settings/setup", "/settings/setup")).toBe(false);
    expect(isSidebarItemActive(repoSettings, "/repos/r1/settings/setup", "/repos/r1/settings/setup")).toBe(false);
  });

  it("marks Settings on every other settings page", () => {
    expect(isSidebarItemActive(globalSettings, "/settings/agents", "/settings/setup")).toBe(true);
    expect(isSidebarItemActive(repoSettings, "/repos/r1/settings/general", "/repos/r1/settings/setup")).toBe(true);
    // A Setup tab the entry does not point at is an ordinary settings page.
    expect(isSidebarItemActive(repoSettings, "/repos/r1/settings/setup", "/settings/setup")).toBe(true);
  });
});

describe("workspace nav", () => {
  it("ends with the workspace Setup", () => {
    expect(WORKSPACE_NAV.at(-1)).toMatchObject({ labelKey: "setup", href: "/workspace/setup" });
  });
});
