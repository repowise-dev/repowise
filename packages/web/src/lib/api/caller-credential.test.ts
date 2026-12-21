import { afterEach, describe, expect, it, vi } from "vitest";
import { asCaller, asReaderHost, callerBearer } from "./caller-credential";

const incoming = vi.hoisted(() => ({ headers: new Headers() }));
vi.mock("next/headers", () => ({ headers: async () => incoming.headers }));

describe("callerBearer", () => {
  it("reads a bearer and nothing else", () => {
    const read = (value?: string) =>
      callerBearer(new Headers(value === undefined ? {} : { authorization: value }));
    expect(read("Bearer abc")).toBe("Bearer abc");
    expect(read("bearer  abc")).toBe("Bearer abc");
    expect(read("Basic dXNlcjpwYXNz")).toBeNull();
    expect(read("Bearer ")).toBeNull();
    expect(read()).toBeNull();
  });
});

describe("asCaller", () => {
  it("replaces the server's key and leaves the fetch cache", () => {
    const init = asCaller(
      { method: "GET", headers: { Authorization: "Bearer server", "X-A": "1" }, next: { revalidate: 30 } },
      "Bearer user",
    );
    expect(new Headers(init.headers).get("authorization")).toBe("Bearer user");
    expect(new Headers(init.headers).get("x-a")).toBe("1");
    expect(init.cache).toBe("no-store");
    expect(init.next).toBeUndefined();
  });
});

describe("asReaderHost", () => {
  it("names the reader's Host and keeps the rest", () => {
    const init = asReaderHost({ method: "GET", headers: { "X-A": "1" } }, "localhost:3000");
    expect(new Headers(init.headers).get("x-forwarded-host")).toBe("localhost:3000");
    expect(new Headers(init.headers).get("x-a")).toBe("1");
    expect(init.method).toBe("GET");
  });

  it("leaves a request with no Host as it was", () => {
    const init = { method: "GET" };
    expect(asReaderHost(init, null)).toBe(init);
  });
});

describe("reads made while rendering on the server", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
    vi.resetModules();
  });

  async function sent(authorization?: string, host = "localhost:3000"): Promise<RequestInit> {
    vi.stubGlobal("window", undefined);
    vi.stubEnv("REPOWISE_API_KEY", "server");
    const fetched = vi.fn(async (_url: string, _init: RequestInit) => Response.json([]));
    vi.stubGlobal("fetch", fetched);
    incoming.headers = new Headers({ host, ...(authorization ? { authorization } : {}) });
    const { listRepos } = await import("./repos");
    await listRepos();
    return fetched.mock.calls[0]![1];
  }

  it("carry the caller's bearer, uncached", async () => {
    const init = await sent("Bearer user");
    expect(new Headers(init.headers).get("authorization")).toBe("Bearer user");
    expect(init.cache).toBe("no-store");
  });

  it("use the server's key when the request has no bearer", async () => {
    const init = await sent();
    expect(new Headers(init.headers).get("authorization")).toBe("Bearer server");
    expect(init.cache).toBeUndefined();
  });

  // A keyless API refuses a name that could be DNS-rebound, so the page's
  // reads must carry the name the browser used, as the /api rewrite does.
  it("name the reader's Host for the API", async () => {
    const init = await sent(undefined, "rebound.example:3000");
    expect(new Headers(init.headers).get("x-forwarded-host")).toBe("rebound.example:3000");
    const own = await sent("Bearer user");
    expect(new Headers(own.headers).get("x-forwarded-host")).toBe("localhost:3000");
    expect(new Headers(own.headers).get("authorization")).toBe("Bearer user");
  });
});
