// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import messages from "../../../messages/en.json";
import { ApiClientError } from "@/lib/api/client";
import WorkspaceLayout from "./layout";

const api = vi.hoisted(() => ({ getWorkspace: vi.fn() }));
vi.mock("@/lib/api/workspace", () => api);
vi.mock("next-intl/server", () => ({
  getTranslations: async () => (key: keyof typeof messages.errors) => messages.errors[key],
}));

const page = async () => render(await WorkspaceLayout({ children: <p>the map</p> }));

describe("a workspace page", () => {
  beforeEach(() => {
    api.getWorkspace.mockReset();
  });

  it("says the caller has no access when the API refuses the workspace", async () => {
    api.getWorkspace.mockRejectedValue(new ApiClientError(403, "outside scope"));
    await page();
    expect(screen.getByRole("alert").textContent).toContain("You can't open the workspace");
    expect(screen.queryByText("the map")).toBeNull();
  });

  it("is shown when the API answers, and left to say so when it is down", async () => {
    api.getWorkspace.mockResolvedValue({ is_workspace: true });
    const { unmount } = await page();
    expect(screen.getByText("the map")).toBeTruthy();
    unmount();
    api.getWorkspace.mockRejectedValue(new ApiClientError(503, "down"));
    await page();
    expect(screen.getByText("the map")).toBeTruthy();
  });
});
