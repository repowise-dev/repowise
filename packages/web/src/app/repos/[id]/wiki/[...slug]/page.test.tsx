import { expect, it, vi } from "vitest";

const redirect = vi.hoisted(() => vi.fn());
const getPageById = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({ redirect }));
vi.mock("@/lib/api/pages", () => ({ getPageById }));

import WikiPageRoute, { generateMetadata } from "./page";

// As Next hands them over, for one encoded segment and for a plain path.
it.each([[["file_page%3Asrc%2Fa%20b.ts"]], [["file_page%3Asrc", "a%20b.ts"]]])(
  "opens the page a wiki link names: %j",
  async (slug) => {
    const params = Promise.resolve({ id: "r1", slug });
    getPageById.mockResolvedValue({ title: "a b.ts" });

    await WikiPageRoute({ params });
    expect(redirect).toHaveBeenLastCalledWith("/repos/r1/docs?page=file_page%3Asrc%2Fa%20b.ts");

    expect(await generateMetadata({ params })).toEqual({ title: "a b.ts" });
    expect(getPageById).toHaveBeenLastCalledWith("file_page:src/a b.ts", "r1");
  },
);
