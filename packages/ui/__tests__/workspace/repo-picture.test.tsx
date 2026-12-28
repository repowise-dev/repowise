import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";

import { connectionsOf, dependencyLinks, mostDependedOn, type RepoLink } from "../../src/workspace/repo-links.js";
import { RepoPicture } from "../../src/workspace/repo-picture.js";
import { PICTURE_CAP, layoutPicture, wrapName, type Picture } from "../../src/workspace/repo-picture-layout.js";

const link = (source: string, target: string, kind = "http", count = 1): RepoLink => ({ source, target, kind, count });
const label = (l: { count: number }) => `${l.count} calls`;

function inFrame(p: Picture) {
  for (const n of p.nodes) {
    expect(n.x).toBeGreaterThan(0);
    expect(n.x).toBeLessThan(p.width);
    expect(n.text.y).toBeGreaterThan(8);
    expect(n.text.y + (n.lines.length - 1) * 15).toBeLessThanOrEqual(p.height);
  }
}

describe("dependencyLinks", () => {
  it("leaves out table names two repositories share, and repositories not in the workspace", () => {
    const named = { ...link("a", "b", "db"), same_name: true };
    const queried = { ...link("a", "b", "db"), same_name: false };
    const kept = dependencyLinks([named, queried, link("a", "b"), link("a", "gone")], ["a", "b"]);
    expect(kept).toEqual([queried, link("a", "b")]);
  });
});

describe("connectionsOf", () => {
  it("says each way once, and links running both ways as one", () => {
    const links = [link("web", "api"), link("api", "web"), link("web", "core", "package"), link("api", "core", "package")];
    expect(connectionsOf("web", links)).toEqual([
      { way: "calls", direction: "both", repos: ["api"] },
      { way: "uses", direction: "out", repos: ["core"] },
    ]);
    expect(connectionsOf("core", links)).toEqual([{ way: "uses", direction: "in", repos: ["api", "web"] }]);
  });
});

describe("mostDependedOn", () => {
  it("counts each repository once, most used first, and leaves shared databases out", () => {
    const links = [link("web", "api"), link("web", "core", "package"), link("api", "core", "package"), link("api", "core"), link("api", "web", "db")];
    expect(mostDependedOn(links)).toEqual([
      { repo: "core", by: 2 },
      { repo: "api", by: 1 },
    ]);
  });
});

describe("layoutPicture", () => {
  it("draws three in a chain as a triangle, each line labelled the way most links run", () => {
    const p = layoutPicture(
      [link("web", "api", "http", 396), link("api", "web", "http", 1), link("web", "core", "package", 4), link("api", "core", "package")],
      label,
    );
    const at = Object.fromEntries(p.nodes.map((n) => [n.id, n]));
    expect(at.web!.y).toBe(at.api!.y);
    expect(at.core!.y).toBeGreaterThan(at.web!.y);
    expect(p.lines).toHaveLength(3);
    const calls = p.lines.find((l) => l.way === "calls")!;
    expect(calls).toMatchObject({ from: "web", to: "api", both: true, count: 397 });
    expect(p.lines.every((l) => l.label)).toBe(true);
    inFrame(p);
  });

  it("points a line both ways only when the same kind of link runs back", () => {
    const back = { ...link("api", "web", "db"), same_name: false };
    expect(layoutPicture([link("web", "api"), back], label).lines).toMatchObject([{ from: "web", way: "calls", both: false }]);
  });

  it("puts what is depended on to the right, in two columns", () => {
    const p = layoutPicture(["b", "c", "d", "e"].map((t) => link("a", t)), label);
    const a = p.nodes.find((n) => n.id === "a")!;
    expect(p.nodes.filter((n) => n !== a).every((n) => n.x > a.x)).toBe(true);
    inFrame(p);
  });

  it("ends on a cycle, and on a chain longer than the columns", () => {
    inFrame(layoutPicture([link("a", "b"), link("b", "c"), link("c", "a")], label));
    const chain = layoutPicture([link("a", "b"), link("b", "c"), link("c", "d"), link("d", "e"), link("a", "e")], label);
    expect(chain.nodes).toHaveLength(5);
    expect(chain.lines).toHaveLength(5);
    inFrame(chain);
  });

  it("bends a line inside one column past the names", () => {
    const long = "averylongnamewithnobreak";
    const p = layoutPicture([link("a", "b"), link("b", "c"), link("c", long), link("b", long)], label);
    const down = p.lines.find((l) => l.from === "c")!;
    const [, x0, y0, , , , , x3, y3] = down.path.split(/[MC ]/).map(Number) as number[];
    const [c, to] = ["c", long].map((id) => p.nodes.find((n) => n.id === id)!);
    expect(c!.x).toBe(to!.x);
    expect([y0, y3]).toEqual([c!.y, to!.y]);
    // Level at both circles, and its middle is outside the longest line of a name.
    expect(Math.min(x0!, x3!)).toBeGreaterThan(c!.x);
    expect((x0! + x3!) / 8 + ((c!.x + 82) * 6) / 8).toBeGreaterThan(c!.x + (15 * 7.6) / 2);
  });

  it("draws the most connected, up to the cap", () => {
    const hub = Array.from({ length: 39 }, (_, i) => link("hub", `r${i}`));
    expect(layoutPicture(hub, label).nodes).toHaveLength(PICTURE_CAP);
    inFrame(layoutPicture(hub, label));
    // Pairs that touch no other pair: each one drawn still has its line.
    const apart = Array.from({ length: 9 }, (_, i) => link(`a${i}`, `z${i}`));
    const p = layoutPicture(apart, label);
    expect(p.lines).toHaveLength(PICTURE_CAP / 2);
    expect(p.nodes).toHaveLength(PICTURE_CAP);
    inFrame(p);
  });
});

describe("wrapName", () => {
  it("breaks after a separator and never drops a letter", () => {
    const name = "payments-reconciliation-service_worker.internalverylongsegment";
    const lines = wrapName(name);
    expect(lines.join("")).toBe(name);
    expect(Math.max(...lines.map((l) => l.length))).toBeLessThanOrEqual(15);
    expect(lines[0]).toBe("payments-");
  });
});

describe("RepoPicture", () => {
  it("links each repository and says the connections in words", () => {
    render(
      <RepoPicture
        links={[link("web", "api")]}
        hrefFor={(r) => (r === "web" ? "/repos/w/overview" : null)}
        copy={{ label: "web calls api.", line: label }}
      />,
    );
    expect(screen.getByRole("group", { name: "web calls api." })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "web" })).toHaveAttribute("href", "/repos/w/overview");
    expect(screen.queryByRole("link", { name: "api" })).toBeNull();
  });
});
