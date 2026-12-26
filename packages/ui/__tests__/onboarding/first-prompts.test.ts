import { describe, expect, it } from "vitest";
import { FIRST_PROMPTS, firstPrompts, workspacePrompt } from "../../src/onboarding/first-prompts.js";

describe("firstPrompts", () => {
  it("names the repo and the facts it was given", () => {
    const [tour, risk, why] = firstPrompts("orbit", {
      hotspot: "src/api.py",
      decision: "Use SQLite",
    });
    expect(tour).toBe(
      "Call Repowise's get_overview (or get_context on the main folders) and give me a tour of orbit: what it does, its main modules, and where I should start reading.",
    );
    expect(risk).toContain("Before I change src/api.py, call Repowise's get_risk on it");
    expect(why).toBe(
      'Call Repowise\'s get_why to explain the decision "Use SQLite" in orbit: why it was made and which code follows it.',
    );
  });

  it("falls back to the worst file, then to questions any repo can answer", () => {
    expect(firstPrompts("orbit", { worst: "src/legacy.py" })[1]).toContain(
      "get_health on src/legacy.py",
    );
    const [, risk, why] = firstPrompts("orbit");
    expect(risk).toBe(FIRST_PROMPTS.risky.replace("{repo}", "orbit"));
    expect(why).toBe(FIRST_PROMPTS.unused.replace("{repo}", "orbit"));
  });

  it("names one of Repowise's tools in every prompt, and never get_answer", () => {
    for (const template of Object.values(FIRST_PROMPTS)) {
      expect(template).toMatch(/[Cc]all Repowise's get_\w+/);
      expect(template).not.toContain("get_answer");
    }
  });
});

describe("workspacePrompt", () => {
  it("names up to three repos, counts more, and tours a lone repo", () => {
    expect(workspacePrompt(["a", "b"])).toContain("show me how a and b depend on each other");
    expect(workspacePrompt(["a", "b", "c", "d"])).toContain("the 4 repos in this workspace");
    expect(workspacePrompt(["a"])).toContain("give me a tour of a");
  });
});
