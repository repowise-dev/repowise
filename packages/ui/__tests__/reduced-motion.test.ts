import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const css = readFileSync(join(__dirname, "../styles/globals.css"), "utf8");

describe("reduced motion", () => {
  it("switches transitions off instead of giving every element a short one", () => {
    const block = css.match(/@media \(prefers-reduced-motion: reduce\) \{\s*\*,[\s\S]*?\n\}/)?.[0];
    expect(block).toContain("transition: none !important;");
    expect(block).not.toContain("transition-duration");
  });
});
