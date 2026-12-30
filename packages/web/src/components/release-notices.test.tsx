// @vitest-environment jsdom
/** The one-line notices of a release: which pages carry one, in both languages. */
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { NextIntlClientProvider, createTranslator } from "next-intl";
import type { ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ReleaseNotice } from "@/components/layout/release-notice";
import en from "../../messages/en.json";
import zh from "../../messages/zh-CN.json";

const at = vi.hoisted(() => ({ locale: "en", messages: {} as object, query: "" }));
vi.mock("next-intl/server", () => ({
  getTranslations: async (namespace: string) =>
    createTranslator({ locale: at.locale, namespace: namespace as never, messages: at.messages as never }),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useParams: () => ({ id: "r1" }),
  useSearchParams: () => new URLSearchParams(at.query),
}));
vi.mock("next/dynamic", () => ({ default: () => () => null }));
vi.mock("swr", () => ({
  default: () => ({ data: undefined, isLoading: true, mutate: vi.fn() }),
  useSWRConfig: () => ({ mutate: vi.fn() }),
}));
vi.mock("@/lib/hooks/use-repo", () => ({ useRepoFileCount: () => null }));
vi.mock("@/components/tests/tests-view", () => ({ TestsView: () => null }));
vi.mock("@/components/security/security-view", () => ({
  SecurityView: () => null,
  SecurityRescanButton: () => null,
}));
vi.mock("@/components/code-health/triage-tab", () => ({ TriageTab: () => null }));
vi.mock("@/lib/api/workspace", () => ({
  getWorkspace: async () => Promise.reject(new Error("off")),
  getWorkspaceContracts: async () => Promise.reject(new Error("off")),
  getWorkspaceDiagnostics: async () => Promise.reject(new Error("off")),
}));

import SecurityPage from "@/app/repos/[id]/security/page";
import TestsPage from "@/app/repos/[id]/tests/page";
import { CodeHealthView } from "@/app/repos/[id]/code-health/code-health-view";
import ContractsPage from "@/app/workspace/contracts/page";
import { DeadCodeTab } from "@/components/risk/dead-code-tab";

/** The notice among a server page's direct children. */
function noticeOf(page: ReactElement): ReactElement {
  const children = (page.props as { children: ReactElement[] }).children;
  return children.find((c) => c?.type === ReleaseNotice) as ReactElement;
}

const params = Promise.resolve({ id: "r1" });
const PAGES: [string, () => Promise<ReactElement>, (m: typeof en) => string][] = [
  ["Tests", async () => noticeOf(await TestsPage({ params })), (m) => m.views.tests.releaseNoticeLine],
  ["Security", async () => noticeOf(await SecurityPage({ params })), (m) => m.views.security.releaseNoticeLine],
  [
    "Contracts",
    async () => noticeOf(await ContractsPage({ searchParams: Promise.resolve({}) })),
    (m) => m.contracts.releaseNoticeLine,
  ],
  ["Dead code", async () => <DeadCodeTab repoId="r1" />, (m) => m.risk.releaseNoticeLine],
  ["Code Health", async () => <CodeHealthView />, (m) => m.views.codeHealth.coChangeNoticeLine],
];

describe("release notices", () => {
  beforeEach(() => {
    window.localStorage.clear();
    // A reader who used the release before this one.
    window.localStorage.setItem("repowise:last-seen-server-version", "0.65.0");
    at.query = "";
  });
  afterEach(cleanup);

  for (const [locale, messages] of [["en", en], ["zh-CN", zh as unknown as typeof en]] as const) {
    it.each(PAGES)(`%s says its line and stays dismissed (${locale})`, async (_name, page, line) => {
      Object.assign(at, { locale, messages });
      const show = async () =>
        render(
          <NextIntlClientProvider locale={locale} messages={messages}>
            {await page()}
          </NextIntlClientProvider>,
        );
      const { unmount } = await show();
      expect(screen.getByText(line(messages), { exact: false })).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: messages.common.dismiss }));
      expect(Object.keys(window.localStorage).filter((k) => k.includes("release-notice"))).toEqual([
        expect.stringMatching(/:v0\.66\.0$/),
      ]);
      unmount();
      await show();
      expect(screen.queryByText(line(messages), { exact: false })).toBeNull();
    });
  }

  it("leaves the health notice off the Dead code tab, which has its own", () => {
    at.query = "tab=dead-code";
    render(<CodeHealthView />);
    expect(screen.queryByText(en.views.codeHealth.coChangeNoticeLine, { exact: false })).toBeNull();
  });
});
