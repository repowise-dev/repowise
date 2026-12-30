import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { useWholeReach, type LoadPage, type ReachResult } from "./use-reach";

const page = (path: string, via: string | null) =>
  ({ transitive_affected: [{ path, depth: 1, via }], transitive_total: 1, next_offset: null, affected_signals: [], test_gaps: [], direct_risks: [] }) as unknown as ReachResult;

/** Two depths of one change: the second is picked before the first one's map is answered. */
function twoDepths() {
  const asked: { answer: (r: ReachResult) => void; fail: (e: Error) => void }[] = [];
  const load: LoadPage = () => new Promise((answer, fail) => asked.push({ answer, fail }));
  const hook = renderHook(({ first }) => useWholeReach(first, ["core.py"], load), { initialProps: { first: page("a.py", null) } });
  hook.rerender({ first: page("b.py", null) });
  return { asked, hook };
}

describe("useWholeReach", () => {
  it("keeps the new depth's map when the old one answers late", async () => {
    const { asked, hook } = twoDepths();
    await act(async () => asked[1]!.answer(page("b.py", "core.py")));
    await waitFor(() => expect(hook.result.current.map).toBe("ready"));
    await act(async () => asked[0]!.answer(page("a.py", "core.py")));
    expect(hook.result.current.map).toBe("ready");
    expect(hook.result.current.reach.files.map((f) => f.path)).toEqual(["b.py"]);
  });

  it("does not put the old depth's failure on the new one", async () => {
    const { asked, hook } = twoDepths();
    await act(async () => asked[0]!.fail(new Error("boom")));
    expect([hook.result.current.map, hook.result.current.error]).toEqual(["reading", null]);
    await act(async () => asked[1]!.answer(page("b.py", "core.py")));
    expect(hook.result.current.map).toBe("ready");
  });
});
