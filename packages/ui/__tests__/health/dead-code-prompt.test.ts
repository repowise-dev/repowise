/** The agent prompt asks for a deletion only of what the engine calls safe to delete. */

import { describe, it, expect } from "vitest";

import {
  buildDeadCodeAiPrompt,
  type DeadCodePromptFinding,
} from "../../src/health/ai-prompts/dead-code-prompt.js";

const SAFE: DeadCodePromptFinding = {
  file_path: "src/old.ts",
  symbol_name: "oldTotal",
  lines: 12,
  safe_to_delete: true,
};

function review(symbol: string, reason: string | null): DeadCodePromptFinding {
  return {
    file_path: "src/hooks.ts",
    symbol_name: symbol,
    lines: 4,
    safe_to_delete: false,
    review_reason: reason,
  };
}

/** The text of one `##` section, its heading included. */
function section(prompt: string, heading: string): string {
  const start = prompt.indexOf(`## ${heading}`);
  expect(start).toBeGreaterThanOrEqual(0);
  const end = prompt.indexOf("\n## ", start + 1);
  return prompt.slice(start, end === -1 ? undefined : end);
}

describe("buildDeadCodeAiPrompt", () => {
  it("keeps findings for review out of the list to delete", () => {
    const prompt = buildDeadCodeAiPrompt({ findings: [review("auditHook", "Its file runs"), SAFE] });

    const safe = section(prompt, "Safe to delete: verify, then remove");
    expect(safe).toContain("oldTotal");
    expect(safe).not.toContain("auditHook");
    const held = section(prompt, "For review: investigate, do not delete");
    expect(held).toContain("auditHook");
    expect(held).toContain("Why not safe to delete: Its file runs");
    expect(held).not.toContain("oldTotal");
    expect(prompt).toContain("**Do not delete anything listed for review.**");
  });

  it("asks for no deletion when nothing is safe, with or without a verdict", () => {
    const prompt = buildDeadCodeAiPrompt({
      findings: [review("auditHook", null), { file_path: "src/unknown.ts", lines: 3 }],
    });

    expect(prompt).toContain("## Dead-code review");
    expect(section(prompt, "For review: investigate, do not delete")).toContain("src/unknown.ts");
    expect(prompt).not.toContain("Safe to delete:");
    expect(prompt).not.toContain("The deletions themselves");
    expect(prompt).not.toContain("before you delete anything");
  });

  it("says nothing about review when every finding is safe", () => {
    const prompt = buildDeadCodeAiPrompt({ findings: [SAFE] });

    expect(prompt).toContain("The deletions themselves");
    expect(prompt).not.toContain("For review");
    expect(prompt).not.toContain("listed for review");
  });

  it("pairs each reason with its symbol in a file that has several", () => {
    const prompt = buildDeadCodeAiPrompt({
      findings: [review("auditHook", "Its file runs"), review("listHook", "Low confidence")],
    });

    expect(prompt).toContain("auditHook: Its file runs; listHook: Low confidence");
  });
});
