import { beforeEach, describe, expect, it, vi } from "vitest";
import LegacyC4Redirect from "../c4/page";
import ZoomRedirect from "../zoom/page";

const redirect = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({ redirect }));

const params = Promise.resolve({ id: "r1" });

/** Saved links from before the Knowledge Graph had a services view are about code. */
describe("saved links to the old maps", () => {
  beforeEach(() => redirect.mockClear());

  it("opens the code for a C4 or a zoom link", async () => {
    await LegacyC4Redirect({ params });
    await ZoomRedirect({ params, searchParams: Promise.resolve({}) });
    expect(redirect.mock.calls).toEqual([["/repos/r1/knowledge-graph?view=code"], ["/repos/r1/knowledge-graph?view=code"]]);
  });

  it("keeps the place a zoom link names", async () => {
    await ZoomRedirect({ params, searchParams: Promise.resolve({ focus: "zm:F:a.py" }) });
    expect(redirect).toHaveBeenCalledWith("/repos/r1/knowledge-graph?focus=zm%3AF%3Aa.py");
  });
});
