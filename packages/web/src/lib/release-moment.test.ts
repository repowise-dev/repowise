// @vitest-environment jsdom

import { beforeEach, describe, expect, it } from "vitest";
import { GLOBAL_NAV, WORKSPACE_NAV, repoNavItems } from "@/components/layout/nav-items";
import {
  NEW_MARK_DAYS,
  activeNewRoutes,
  decideMoment,
  highlightRepoId,
  rememberRepo,
  linkPullRequests,
  navOwnsRoute,
  previewMoment,
  repoIdFromPath,
  resolveHighlightHref,
  takeUpgradeMoment,
  upgradeMoment,
  visitNewSurface,
} from "./release-moment";

const HL = (href: string | null) => ({ id: "x", title: "X", blurb: "", href });

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
});

describe("upgradeMoment", () => {
  it("shows nothing on a first visit, a repeat, or a downgrade", () => {
    expect(upgradeMoment(null, "0.57.0", true)).toBe("none");
    expect(upgradeMoment("0.57.0", "0.57.0", true)).toBe("none");
    expect(upgradeMoment("0.57.1", "0.57.0", true)).toBe("none");
  });

  it("opens the dialog for a minor release or one with highlights", () => {
    expect(upgradeMoment("0.56.3", "0.57.0", false)).toBe("dialog");
    expect(upgradeMoment("0.57.0", "0.57.1", true)).toBe("dialog");
  });

  it("shows the quiet note for a patch", () => {
    expect(upgradeMoment("0.57.0", "0.57.1", false)).toBe("notice");
  });
});

describe("takeUpgradeMoment", () => {
  it("stores silently on the first visit, then fires once per version", () => {
    expect(takeUpgradeMoment("0.56.0", false)).toBe("none");
    expect(takeUpgradeMoment("0.57.0", true)).toBe("dialog");
    expect(takeUpgradeMoment("0.57.0", true)).toBe("none");
    expect(takeUpgradeMoment("0.57.1", false)).toBe("notice");
    expect(takeUpgradeMoment("0.57.1", false)).toBe("none");
  });
});

describe("browsers from before the last-seen key", () => {
  it("counts earlier repowise state as an upgrade", () => {
    window.localStorage.setItem("repowise:upgrade-banner-dismissed:v0.55.0", "1");
    expect(takeUpgradeMoment("0.57.0", true)).toBe("dialog");
    expect(takeUpgradeMoment("0.57.0", true)).toBe("none");
  });

  it("counts underscore keys too, and a patch gets the note", () => {
    window.localStorage.setItem("repowise_chat_hint_seen", "1");
    expect(takeUpgradeMoment("0.57.1", false)).toBe("notice");
  });

  it("keeps a truly fresh browser quiet", () => {
    window.localStorage.setItem("theme", "dark");
    expect(takeUpgradeMoment("0.57.0", true)).toBe("none");
  });
});

describe("links", () => {
  it("resolves repo-scoped routes for the current repository only", () => {
    expect(resolveHighlightHref("/repos/:id/chat", "my repo")).toBe("/repos/my%20repo/chat");
    expect(resolveHighlightHref("/repos/:id/chat", null)).toBeNull();
    expect(resolveHighlightHref("/settings", null)).toBe("/settings");
    expect(repoIdFromPath("/repos/abc/overview")).toBe("abc");
    expect(repoIdFromPath("/settings")).toBeNull();
  });

  it("links PR refs outside code spans", () => {
    expect(linkPullRequests("Charts (#3860, #3843) and `#1`")).toBe(
      "Charts ([#3860](https://github.com/repowise-dev/repowise/pull/3860), " +
        "[#3843](https://github.com/repowise-dev/repowise/pull/3843)) and `#1`",
    );
    expect(linkPullRequests("[#5](x) and a#6")).toBe("[#5](x) and a#6");
  });

  it("reads the preview query", () => {
    expect(previewMoment("?whats-new=preview")).toBe("dialog");
    expect(previewMoment("?whats-new=patch")).toBe("notice");
    expect(previewMoment("?x=1")).toBeNull();
  });
});

describe("decideMoment", () => {
  it("replays a preview without touching what the browser has seen", () => {
    expect(decideMoment("0.57.0", [], "?whats-new=preview")).toEqual({ moment: "dialog", preview: true });
    expect(window.localStorage.getItem("repowise:last-seen-server-version")).toBeNull();
  });

  it("opens the dialog on a real upgrade with highlights", () => {
    window.localStorage.setItem("repowise:last-seen-server-version", "0.56.0");
    expect(decideMoment("0.57.0", [HL("/settings")], "")).toEqual({ moment: "dialog", preview: false });
  });

  it("stays quiet on a tour load and keeps the upgrade for the next session", () => {
    window.localStorage.setItem("repowise:last-seen-server-version", "0.56.0");
    expect(decideMoment("0.57.0", [], "?tour=1")).toEqual({ moment: "none", preview: false });
    expect(window.localStorage.getItem("repowise:last-seen-server-version")).toBe("0.56.0");
  });
});

describe("New marks", () => {
  // The 0.66.0 highlight routes.
  const ROUTES = [
    "/repos/:id/review",
    "/repos/:id/overview",
    "/repos/:id/docs",
    "/repos/:id/code-health?tab=dead-code",
    "/workspace/system-map",
  ];
  const HIGHLIGHTS = [...ROUTES.map(HL), HL(null)];
  const marked = (version = "0.66.0") =>
    [...GLOBAL_NAV, ...WORKSPACE_NAV, ...repoNavItems("abc")]
      .filter((i) => activeNewRoutes(version).some((r) => navOwnsRoute(r, i.href, i.exact)))
      .map((i) => i.href);
  const upgrade = (from: string, to: string, highlights = HIGHLIGHTS) => {
    window.localStorage.setItem("repowise:last-seen-server-version", from);
    window.sessionStorage.clear();
    return decideMoment(to, highlights, "");
  };
  const ALL = [
    "/workspace/system-map",
    "/repos/abc/overview",
    "/repos/abc/review",
    "/repos/abc/docs",
    "/repos/abc/code-health",
  ];

  it("marks exactly the nav entries the highlights live under", () => {
    upgrade("0.65.0", "0.66.0");
    expect(marked()).toEqual(ALL);
  });

  it("clears a page's mark on a visit, whatever tab opens", () => {
    upgrade("0.65.0", "0.66.0");
    visitNewSurface("/repos/abc/code-health");
    visitNewSurface("/repos/abc/docs/some/page");
    visitNewSurface("/repos/abc");
    visitNewSurface("/workspace");
    expect(marked()).toEqual(ALL.slice(0, 3));
  });

  it("drops every mark after the window", () => {
    upgrade("0.65.0", "0.66.0");
    const day = 24 * 60 * 60 * 1000;
    expect(activeNewRoutes("0.66.0", Date.now() + (NEW_MARK_DAYS - 1) * day)).toHaveLength(ROUTES.length);
    expect(activeNewRoutes("0.66.0", Date.now() + (NEW_MARK_DAYS + 1) * day)).toEqual([]);
  });

  it("marks nothing on a first visit or a replay", () => {
    decideMoment("0.66.0", HIGHLIGHTS, "?whats-new=preview");
    decideMoment("0.66.0", HIGHLIGHTS, "");
    expect(marked()).toEqual([]);
  });

  it("keeps a release's marks through its patches", () => {
    upgrade("0.65.0", "0.66.0");
    visitNewSurface("/repos/abc/review");
    expect(upgrade("0.66.0", "0.66.1", []).moment).toBe("notice");
    expect(marked("0.66.1")).toEqual(ALL.filter((href) => !href.endsWith("/review")));
  });

  describe("with the marks an earlier release stored", () => {
    beforeEach(() => {
      window.localStorage.setItem(
        "repowise:new-surfaces",
        JSON.stringify({
          version: "0.65.0",
          since: Date.now(),
          routes: ["/repos/:id/decisions", "/repos/:id/overview"],
          visited: ["/repos/:id/overview"],
        }),
      );
    });

    it("replaces them, visits included", () => {
      upgrade("0.65.0", "0.66.0");
      expect(marked()).toEqual(ALL);
    });

    it("ignores them before the upgrade is recorded, or when it has no highlights", () => {
      window.localStorage.setItem("repowise:last-seen-server-version", "0.65.0");
      expect(marked("0.65.0")).toEqual(["/repos/abc/decisions"]);
      expect(marked()).toEqual([]);
      decideMoment("0.66.0", HIGHLIGHTS, "?tour=1");
      expect(marked()).toEqual([]);
      decideMoment("0.66.0", HIGHLIGHTS, "");
      expect(marked()).toEqual(ALL);
      upgrade("0.66.0", "0.67.1", []);
      expect(marked("0.67.1")).toEqual([]);
      expect(marked("0.67.1.dev0")).toEqual([]);
    });
  });

  it("reads a damaged value as no marks", () => {
    for (const raw of ["{", "null", '{"routes":["/settings"],"visited":[]}']) {
      window.localStorage.setItem("repowise:new-surfaces", raw);
      expect(activeNewRoutes("0.66.0")).toEqual([]);
    }
  });

  it("lets neither the root nor an exact entry claim pages beneath it", () => {
    expect(navOwnsRoute("/settings", "/")).toBe(false);
    expect(navOwnsRoute("/workspace/system-map", "/workspace", true)).toBe(false);
    expect(navOwnsRoute("/workspace", "/workspace", true)).toBe(true);
    expect(navOwnsRoute("/settings/setup", "/settings")).toBe(true);
    expect(navOwnsRoute("/repos/:id", "/repos/abc/chat")).toBe(false);
  });
});

describe("highlight repository", () => {
  it("uses the page's repo, else the last opened, else the first listed", () => {
    rememberRepo("/workspace", "first");
    expect(highlightRepoId("/workspace")).toBe("first");
    rememberRepo("/repos/abc/chat", "first");
    expect(highlightRepoId("/workspace")).toBe("abc");
    rememberRepo("/settings", "first");
    expect(highlightRepoId("/settings")).toBe("abc");
    expect(highlightRepoId("/repos/xyz/overview")).toBe("xyz");
  });

  it("is null with no repositories", () => {
    rememberRepo("/", null);
    expect(highlightRepoId("/")).toBeNull();
  });

  it("does not count as earlier use", () => {
    rememberRepo("/repos/abc/chat", null);
    expect(takeUpgradeMoment("0.57.0", true)).toBe("none");
  });
});
