import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { middleware } from "./middleware";

function api(workspace: unknown, repos: unknown) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      Response.json(String(url).endsWith("/api/workspace") ? workspace : repos),
    ),
  );
}

const home = () => middleware(new NextRequest("http://localhost:3000/"));

afterEach(() => vi.unstubAllGlobals());

describe("middleware on /", () => {
  it("redirects to the one repository's overview before any page renders", async () => {
    api({ is_workspace: false }, [{ id: "r1" }]);
    const res = await home();
    expect(res.status).toBe(307);
    expect(res.headers.get("location")).toBe("http://localhost:3000/repos/r1/overview");
  });

  it("redirects a workspace to /workspace", async () => {
    api({ is_workspace: true }, [{ id: "r1" }, { id: "r2" }]);
    expect((await home()).headers.get("location")).toBe("http://localhost:3000/workspace");
  });

  it("leaves several repositories, or an API it cannot reach, to the page", async () => {
    api({ is_workspace: false }, [{ id: "r1" }, { id: "r2" }]);
    expect((await home()).headers.get("location")).toBeNull();
    vi.stubGlobal("fetch", vi.fn(async () => { throw new Error("down"); }));
    expect((await home()).headers.get("location")).toBeNull();
  });
});
