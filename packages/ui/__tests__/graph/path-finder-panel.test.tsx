import { describe, it, expect, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { PathFinderPanel } from "../../src/graph/path-finder-panel.js";

describe("PathFinderPanel", () => {
  it("renders title and disabled find button when inputs are empty", () => {
    render(
      <PathFinderPanel
        searchNodes={vi.fn().mockResolvedValue([])}
        findPath={vi.fn().mockResolvedValue({ path: [], distance: 0, explanation: "" })}
        onPathFound={vi.fn()}
        onClear={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(screen.getAllByText("Find Path").length).toBeGreaterThan(0);
    const findBtn = screen.getByRole("button", { name: /Find Path/i });
    expect((findBtn as HTMLButtonElement).disabled).toBe(true);
  });

  it("pre-fills inputs from initialFrom / initialTo", () => {
    render(
      <PathFinderPanel
        searchNodes={vi.fn().mockResolvedValue([])}
        findPath={vi.fn().mockResolvedValue({ path: [], distance: 0, explanation: "" })}
        onPathFound={vi.fn()}
        onClear={vi.fn()}
        onClose={vi.fn()}
        initialFrom="src/a.ts"
        initialTo="src/b.ts"
      />,
    );
    expect((screen.getByPlaceholderText("From file...") as HTMLInputElement).value).toBe("src/a.ts");
    expect((screen.getByPlaceholderText("To file...") as HTMLInputElement).value).toBe("src/b.ts");
  });

  it("marks only the steps the server guessed", async () => {
    const path = ["src/a.py::start", "src/b.py::run", "src/c.py::stop"];
    render(
      <PathFinderPanel
        searchNodes={vi.fn().mockResolvedValue([])}
        findPath={vi.fn().mockResolvedValue({ path, distance: 2, explanation: "", guessed_hops: [1] })}
        onPathFound={vi.fn()}
        onClear={vi.fn()}
        onClose={vi.fn()}
        initialFrom={path[0]!}
        initialTo={path[2]!}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Find Path/i }));
    const rows = await screen.findAllByRole("listitem");
    expect(rows.map((row) => row.textContent!.includes("name match"))).toEqual([false, false, true]);
  });

  it("opens the suggestions only while the reader is in the field, and searches once per text", async () => {
    vi.useFakeTimers();
    try {
      const search = vi.fn((q: string) =>
        Promise.resolve(q === "none" ? [] : [{ node_id: q ? "src/found.ts" : "src/top.ts", language: "typescript", symbol_count: 1 }]),
      );
      // A new function on every render, as the hosts pass it.
      const panel = () => (
        <PathFinderPanel
          searchNodes={(q) => search(q)}
          findPath={vi.fn().mockResolvedValue({ path: ["src/a.ts", "src/b.ts"], distance: 1, explanation: "" })}
          onPathFound={vi.fn()}
          onClear={vi.fn()}
          onClose={vi.fn()}
          initialTo="src/b.ts"
        />
      );
      const settle = () => act(() => vi.advanceTimersByTimeAsync(400));
      const option = () => screen.queryByRole("button", { name: /found\.ts/ });
      const { rerender } = render(panel());
      await settle();
      expect(option()).toBeNull();

      const from = screen.getByPlaceholderText("From file...");
      fireEvent.focus(from);
      expect(screen.getByText("Top files by importance")).toBeTruthy();
      fireEvent.change(from, { target: { value: "src/a.ts" } });
      await settle();
      expect(option()).not.toBeNull();

      // Nothing matches: no list, and not the top files either.
      fireEvent.change(from, { target: { value: "none" } });
      await settle();
      expect(option()).toBeNull();
      expect(screen.queryByText("Top files by importance")).toBeNull();

      // Enter before the search for the new text has answered.
      fireEvent.change(from, { target: { value: "src/aa.ts" } });
      fireEvent.keyDown(from, { key: "Enter" });
      await settle();
      expect(screen.getByText("1 hop")).toBeTruthy();
      expect(option()).toBeNull();

      const searches = search.mock.calls.length;
      rerender(panel());
      await settle();
      expect(option()).toBeNull();
      expect(search.mock.calls.length).toBe(searches);
    } finally {
      vi.useRealTimers();
    }
  });

  it("ignores the answer to an older text that arrives last", async () => {
    vi.useFakeTimers();
    try {
      // The first search answers after the second.
      const search = (q: string) =>
        new Promise<{ node_id: string; language: string; symbol_count: number }[]>((done) =>
          setTimeout(() => done([{ node_id: `src/${q || "top"}.ts`, language: "typescript", symbol_count: 1 }]), q === "old" ? 2000 : 10),
        );
      render(
        <PathFinderPanel searchNodes={search} findPath={vi.fn()} onPathFound={vi.fn()} onClear={vi.fn()} onClose={vi.fn()} />,
      );
      const from = screen.getByPlaceholderText("From file...");
      fireEvent.focus(from);
      fireEvent.change(from, { target: { value: "old" } });
      await act(() => vi.advanceTimersByTimeAsync(400));
      fireEvent.change(from, { target: { value: "newer" } });
      await act(() => vi.advanceTimersByTimeAsync(400));
      await act(() => vi.advanceTimersByTimeAsync(3000));
      expect(screen.getByRole("button", { name: /newer\.ts/ })).toBeTruthy();
      expect(screen.queryByRole("button", { name: /old\.ts/ })).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("names the files whole, and tells two of the same name apart by their folders", async () => {
    const path = ["app/users/api/index.ts", "app/orders/api/index.ts::total"];
    render(
      <PathFinderPanel
        searchNodes={vi.fn().mockResolvedValue([])}
        findPath={vi.fn().mockResolvedValue({ path, distance: 1, explanation: "" })}
        onPathFound={vi.fn()}
        onClear={vi.fn()}
        onClose={vi.fn()}
        initialFrom={path[0]!}
        initialTo={path[1]!}
      />,
    );
    // The field holds the whole path; what covers it out of focus is not read out.
    const from = screen.getByRole("textbox", { name: "From file..." }) as HTMLInputElement;
    expect(from.value).toBe(path[0]);
    expect(from.className).toContain("not-focus:text-transparent");

    fireEvent.click(screen.getByRole("button", { name: /Find Path/i }));
    const rows = await screen.findAllByRole("listitem");
    // Full path for a screen reader; the folder that differs is in the part that never clips.
    expect(rows[1]!.querySelector(".sr-only")!.textContent).toBe(path[1]);
    expect(rows.map((row) => row.querySelector(".shrink-\\[0\\.01\\]")!.textContent)).toEqual(["users/api", "orders/api"]);
    expect(rows[1]!.textContent).toContain("index.ts total");
  });

  it("shows a host's own names, and clears the result", async () => {
    render(
      <PathFinderPanel
        searchNodes={vi.fn().mockResolvedValue([{ node_id: "svc:1", language: "", symbol_count: 0 }])}
        findPath={vi.fn().mockResolvedValue({ path: [], distance: -1, explanation: "" })}
        onPathFound={vi.fn()}
        onClear={vi.fn()}
        onClose={vi.fn()}
        initialFrom="svc:1"
        initialTo="svc:2"
        describeOption={() => ({ label: "checkout", detail: "12 routes" })}
      />,
    );
    const from = screen.getByRole("textbox", { name: "From file..." }) as HTMLInputElement;
    expect(from.className).not.toContain("text-transparent");
    fireEvent.focus(from);
    expect(await screen.findByRole("button", { name: /checkout.*12 routes/ })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Find Path/i }));
    expect((await screen.findByRole("status")).textContent).toBe("No path found between these nodes.");
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.queryByRole("status")).toBeNull();
  });
});
