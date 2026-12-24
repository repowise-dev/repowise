// @vitest-environment jsdom

import { cleanup, render, screen } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import { afterEach, describe, expect, it } from "vitest";
import type { ZoomNode } from "@repowise-dev/ui/zoom";
import messages from "../../../messages/en.json";
import { ZoomEntryFiles } from "./zoom-entry-files";

afterEach(cleanup);

const box = (entry_files: ZoomNode["entry_files"], count: number) =>
  ({ path: "src/api", entry_files, metrics: { entry_point_count: count } }) as ZoomNode;

const show = (node: ZoomNode) =>
  render(
    <NextIntlClientProvider locale="en" messages={messages}>
      <ZoomEntryFiles node={node} repoId="r1" />
    </NextIntlClientProvider>,
  );

describe("ZoomEntryFiles", () => {
  it("links a file to its walkthrough, else to its file page, and counts the rest", () => {
    const page = "flow_page:src/api/main.py::run";
    show(
      box(
        [
          { path: "src/api/main.py", walkthrough_page_id: page },
          { path: "src/api/jobs/tick.py", walkthrough_page_id: null },
        ],
        5,
      ),
    );
    expect(screen.getByRole("link", { name: /walkthrough that starts in src\/api\/main\.py/ }).getAttribute("href")).toBe(
      `/repos/r1/docs?page=${encodeURIComponent(page)}`,
    );
    expect(screen.getByRole("link", { name: "jobs/tick.py" }).getAttribute("href")).toBe(
      "/repos/r1/files/src/api/jobs/tick.py",
    );
    expect(screen.getByText("and 3 more")).toBeTruthy();
  });

  it("shows nothing for a box without entry files, nor on an older server", () => {
    expect(show(box([], 0)).container.innerHTML).toBe("");
    expect(show(box(undefined, 4)).container.innerHTML).toBe("");
  });
});
