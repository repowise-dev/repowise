import { describe, expect, it } from "vitest";
import { workspaceRepoPath } from "./repo-path";

describe("workspaceRepoPath", () => {
  it("names the root's folder for the repo at the workspace root", () => {
    expect(workspaceRepoPath(".", "/home/dev/ws-root")).toBe("ws-root");
  });

  it("reads a Windows root and a trailing separator", () => {
    expect(workspaceRepoPath(".", "C:\\code\\ws-root")).toBe("ws-root");
    expect(workspaceRepoPath(".", "/home/dev/ws-root/")).toBe("ws-root");
  });

  it("leaves a nested repo's path as stored", () => {
    expect(workspaceRepoPath("svc", "/home/dev/ws-root")).toBe("svc");
    expect(workspaceRepoPath("services/api", "/home/dev/ws-root")).toBe("services/api");
  });

  it("keeps the stored path when there is no root to name", () => {
    expect(workspaceRepoPath(".", null)).toBe(".");
    expect(workspaceRepoPath(".", "/")).toBe(".");
  });
});
