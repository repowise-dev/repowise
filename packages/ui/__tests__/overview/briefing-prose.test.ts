import { describe, expect, it } from "vitest";
import { briefingSections, citedId, linkCitations, plainText, sectionRow } from "../../src/overview/briefing-prose.js";
import { briefingEnglish, type Briefing } from "../../src/overview/change-briefing-model.js";

describe("briefing sections", () => {
  it("cut at level-two headings, outside code fences, with an anchor of their own each", () => {
    const sections = briefingSections(
      ["Lead line.", "## Notes", "a", "```", "## not a heading", "```", "## Notes", "b"].join("\n"),
    );
    expect(sections.map((s) => [s.title, s.slug])).toEqual([
      [null, "top"],
      ["Notes", "notes"],
      ["Notes", "notes-2"],
    ]);
    expect(sections[1]?.body).toContain("## not a heading");
  });
});

describe("citations", () => {
  it("become links that read back as the change, several to a bracket too", () => {
    expect(linkCitations("Done [pr-12], [pr-853, pr-850] and [x](https://e.com).")).toBe(
      "Done [pr-12](#change=pr-12), [pr-853](#change=pr-853), [pr-850](#change=pr-850) and [x](https://e.com).",
    );
    expect(linkCitations("Run [pre-commit] on [node-18].")).toBe("Run [pre-commit] on [node-18].");
    expect(linkCitations("[pr-12](https://x)")).toBe("[pr-12](https://x)");
    for (const code of ["`[pr-1]`", "```\n[pr-1]\n```", "~~~md\n[pr-1]\n~~~"]) expect(linkCitations(code)).toBe(code);
    expect(citedId("#change=pr-12")).toBe("pr-12");
    expect(citedId("#change=pr-%E0%A4%A")).toBe("pr-%E0%A4%A");
    expect(citedId("https://e.com")).toBeNull();
  });
});

describe("plain text", () => {
  it("keeps identifiers, refs and names as written", () => {
    expect(plainText("Raise **max_size** in `a_b.c_d` and _carefully_ read C# from #12.")).toBe(
      "Raise max_size in a_b.c_d and carefully read C# from #12.",
    );
  });
});

describe("quotes and arrows", () => {
  it("loses the quote mark and keeps the arrow", () => {
    expect(plainText("> Calls resolve -> types\n> in [pre-commit] too")).toBe("Calls resolve -> types in [pre-commit] too");
  });
});

describe("a section's preview", () => {
  const refs = { "pr-1": "#1", "pr-2": "#2", "pr-3": "#3" };
  const gist = (body: string, known: Record<string, string> = refs) => {
    const [section] = briefingSections(linkCitations(`## Notes\n${body}`));
    return sectionRow(section!, { refs: known } as unknown as Briefing, briefingEnglish).gist;
  };

  it("drops citations that only support the words before them", () => {
    expect(gist("Adds a cache [pr-1], [pr-2] and [pr-3]. More.")).toBe("Adds a cache.");
    expect(gist("Adds a cache ([pr-1, pr-2]) and a queue (see [pr-3]).")).toBe("Adds a cache and a queue.");
  });

  it("skips a line that is nothing without its citations", () => {
    expect(gist("- Notable ones: [pr-1], [pr-2], and [pr-3].\n- The cache is off by default [pr-1].")).toBe(
      "The cache is off by default. (+1 more)",
    );
    expect(gist("The work in [pr-1] is large. The queue drains twice as fast [pr-2].")).toBe("The queue drains twice as fast.");
    expect(gist("The rule about [pr-1] changed. Old names still work.")).toBe("Old names still work.");
    expect(gist("Worth a look:\n[pr-1] renames the store. Old names still work.")).toBe("Old names still work.");
  });

  it("writes the refs when every line needs them, and nothing when one is unknown", () => {
    expect(gist("- Notable ones: [pr-1], [pr-2, pr-3].")).toBe("Notable ones: #1, #2, #3.");
    expect(gist("- Notable ones: [pr-1], [pr-2].", {})).toBe("");
  });
});
