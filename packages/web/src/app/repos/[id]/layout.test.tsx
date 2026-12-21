// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiClientError } from "@/lib/api/client";

const mocks = vi.hoisted(() => ({
  getRepo: vi.fn(),
  notFound: vi.fn(() => {
    throw new Error("NEXT_NOT_FOUND");
  }),
  redirect: vi.fn(),
}));

vi.mock("@/lib/api/repos", () => ({ getRepo: mocks.getRepo }));
vi.mock("next/navigation", () => ({ notFound: mocks.notFound, redirect: mocks.redirect }));
vi.mock("@/components/dashboard/active-job-banner-wrapper", () => ({ ActiveJobBannerWrapper: () => null }));
vi.mock("@/components/layout/page-transition", () => ({ PageTransition: () => null }));
vi.mock("@/components/layout/reindex-hint-banner", () => ({ ReindexHintBanner: () => null }));
vi.mock("@/components/layout/repo-breadcrumb", () => ({ RepoBreadcrumb: () => null }));
vi.mock("@/components/chat/repository-chat-provider", () => ({ RepositoryChatProvider: () => null }));
vi.mock("@/components/chat/repository-chat-dock", () => ({ RepositoryChatDock: () => null }));

import RepoLayout from "./layout";

const layout = () => RepoLayout({ children: null, params: Promise.resolve({ id: "r1" }) });

describe("a repository page whose record cannot be read", () => {
  beforeEach(() => {
    mocks.getRepo.mockReset();
    mocks.notFound.mockClear();
    mocks.redirect.mockClear();
  });

  it("shows the missing-repository state when the API does not know it", async () => {
    mocks.getRepo.mockRejectedValue(new ApiClientError(404, "gone"));
    await expect(layout()).rejects.toThrow("NEXT_NOT_FOUND");
    expect(mocks.notFound).toHaveBeenCalled();
  });

  it("keeps the URL and hands a failed read to the error boundary", async () => {
    const down = new ApiClientError(503, "down");
    mocks.getRepo.mockRejectedValue(down);
    await expect(layout()).rejects.toBe(down);
    expect(mocks.redirect).not.toHaveBeenCalled();
    expect(mocks.notFound).not.toHaveBeenCalled();
  });
});
