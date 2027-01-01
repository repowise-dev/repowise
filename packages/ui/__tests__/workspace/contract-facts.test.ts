import { expect, it } from "vitest";
import { contractMetaEntries, contractMetaText, missingRouteProse } from "../../src/workspace/contract-facts.js";

const place = (n: number) => ({ symbol_id: `app/db.py::Store::f${n}`, verb: "insert", line: n });

it("names the other functions that use a table", () => {
  expect(contractMetaEntries({ places: [place(12)], table: "orders" })).toEqual([
    ["table", "orders"],
    ["places", "Store.f12 (insert, line 12)"],
  ]);
});

it("keeps recorded values for a prompt and words them for a reader", () => {
  const meta = { extraction_layer: "regex", framework: "spring_gateway", table: "user_roles" };
  const entries = contractMetaEntries(meta);
  expect(entries.map(([, value]) => value)).toEqual(Object.values(meta));
  expect(entries.map(([key, value]) => contractMetaText(key, value))).toEqual([
    "Text pattern",
    "spring gateway",
    "user_roles",
  ]);
});

it("caps a long list of functions and says how many are left", () => {
  const places = Array.from({ length: 12 }, (_, i) => place(i));
  expect(contractMetaEntries({ places })[0]?.[1]).toMatch(/line 9\) and 2 more$/);
});

it("says how a call with no route is used only when that was proven", () => {
  const missing = (usage: "unused" | "used" | "tests_only" | "unknown", used_in: string[] = []) =>
    missingRouteProse({ repo: "api", commit: "0123456789", line: 1, function: "loadTeams", usage, used_in });
  const found = "None of the routes read in \`api\` at commit 0123456 fits this call.";
  expect(missing("unused")).toBe(
    `${found} Nothing in this workspace uses \`loadTeams\`, so it is probably a leftover.`,
  );
  expect(missing("used", ["a.ts"])).toBe(`${found} \`loadTeams\` is used in \`a.ts\`, so it may fail for users.`);
  expect(missing("used", ["a.ts", "b.ts", "c.ts"])).toContain("used in `a.ts` and 2 more files,");
  expect(missing("tests_only")).toBe(`${found} Only tests use \`loadTeams\`.`);
  expect(missing("unknown")).toBe(found);
});
