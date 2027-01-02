// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { markVersionSeen, usedBefore } from "@/lib/release-moment";
import en from "../../../messages/en.json";
import zh from "../../../messages/zh-CN.json";
import { PageReleaseNotice } from "./release-notice";

const show = (page: "review" | "overview" | "docs" | "systemMap", locale = "en", messages: object = en) =>
  render(
    <NextIntlClientProvider locale={locale} messages={messages as typeof en}>
      <PageReleaseNotice page={page} />
    </NextIntlClientProvider>,
  );

beforeEach(() => window.localStorage.clear());
afterEach(cleanup);

describe("usedBefore", () => {
  it("is false for a new browser, before and after its version is stored", () => {
    expect(usedBefore("0.66.0")).toBe(false);
    markVersionSeen("0.66.0");
    expect(usedBefore("0.66.0")).toBe(false);
    markVersionSeen("0.67.0");
    expect(usedBefore("0.66.0")).toBe(false);
    expect(usedBefore("0.67.0")).toBe(true);
  });

  it("is true for a browser that used an earlier release", () => {
    window.localStorage.setItem("repowise:last-seen-server-version", "0.65.0");
    expect(usedBefore("0.66.0")).toBe(true);
  });

  it("is true for a browser that was new in a release that stored no first version", () => {
    window.localStorage.setItem("repowise:new-browser", "1");
    window.localStorage.setItem("repowise:last-seen-server-version", "0.65.0");
    markVersionSeen("0.66.0");
    expect(usedBefore("0.66.0")).toBe(true);
  });
});

describe("PageReleaseNotice", () => {
  it("shows nothing to someone new to repowise", () => {
    const { container } = show("review");
    expect(container.textContent).toBe("");
  });

  for (const [locale, m] of [["en", en], ["zh-CN", zh]] as const) {
    it.each(["review", "overview", "docs", "systemMap"] as const)(`%s: line, detail, dismissal (${locale})`, (page) => {
      window.localStorage.setItem("repowise:last-seen-server-version", "0.65.0");
      const copy = m.shell.pageNotices[page];
      const { unmount } = show(page, locale, m);
      expect(screen.getByText(copy.line, { exact: false })).toBeTruthy();
      const toggle = screen.getByRole("button", { name: m.shell.pageNotices.more });
      fireEvent.click(toggle);
      expect(toggle.getAttribute("aria-expanded")).toBe("true");
      expect(screen.getByText(copy.detail)).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: m.common.dismiss }));
      unmount();
      expect(show(page, locale, m).container.textContent).toBe("");
    });
  }
});
