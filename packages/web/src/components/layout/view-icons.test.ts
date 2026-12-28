/** A nav row and its page header draw the view's icon from the shared list. */
import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { VIEW_ICONS, type ViewKey } from "@repowise-dev/ui/view-icons";

import { GLOBAL_NAV, repoNavItems } from "./nav-items";

/** Nav `labelKey`s that differ from the view's key. */
const NAV_ALIASES: Record<string, ViewKey> = { contributors: "ownership", usageAndSavings: "usage" };

/** `[view, page file under app/repos/[id]]` for every header that carries an icon. */
const HEADERS: [ViewKey, string][] = [
  ["codeHealth", "code-health/code-health-view.tsx"],
  ["commits", "commits/page.tsx"],
  ["decisions", "decisions/page.tsx"],
  ["files", "files/page.tsx"],
  ["knowledgeGraph", "knowledge-graph/page.tsx"],
  ["knowledgeGraph", "knowledge-graph/services-view.tsx"],
  ["ownership", "owners/page.tsx"],
  ["ownership", "owners/[owner]/page.tsx"],
  ["production", "production/page.tsx"],
  ["refactoring", "refactoring/page.tsx"],
  ["review", "review/page.tsx"],
  ["security", "security/page.tsx"],
  ["stats", "stats/page.tsx"],
  ["tests", "tests/page.tsx"],
  ["usage", "costs/page.tsx"],
];

describe("view icons", () => {
  const rows = [...repoNavItems("r"), ...GLOBAL_NAV.filter((i) => i.labelKey === "settings")];

  it.each(rows)("nav row $label", ({ labelKey, icon }) => {
    expect(icon).toBe(VIEW_ICONS[NAV_ALIASES[labelKey] ?? (labelKey as ViewKey)]);
  });

  it.each(HEADERS)("%s header in %s", (view, file) => {
    const source = readFileSync(path.resolve(__dirname, "../../app/repos/[id]", file), "utf8");
    const drawn = [...source.matchAll(/icon=\{<([\w.]+)/g)].map((m) => m[1]);
    // A person's profile header shows their avatar in the icon's place.
    const icons = drawn.filter((name) => name !== "OwnerAvatar");
    expect(icons.length).toBeGreaterThan(0);
    expect(icons).toEqual(icons.map(() => `VIEW_ICONS.${view}`));
  });
});
