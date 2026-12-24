import { expect, it } from "vitest";
import { contractMetaEntries } from "../../src/workspace/contract-facts.js";

const place = (n: number) => ({ symbol_id: `app/db.py::Store::f${n}`, verb: "insert", line: n });

it("names the other functions that use a table", () => {
  expect(contractMetaEntries({ places: [place(12)], table: "orders" })).toEqual([
    ["table", "orders"],
    ["places", "Store.f12 (insert, line 12)"],
  ]);
});

it("caps a long list of functions and says how many are left", () => {
  const places = Array.from({ length: 12 }, (_, i) => place(i));
  expect(contractMetaEntries({ places })[0]?.[1]).toMatch(/line 9\) and 2 more$/);
});
