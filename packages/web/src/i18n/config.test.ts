import { describe, expect, it } from "vitest";
import { createTranslator } from "next-intl";
import { LOCALES, LOCALE_LABELS, localeDirection, resolveLocale } from "./config";
import ar from "../../messages/ar.json";

describe("locale registry", () => {
  it("offers Arabic under its own name", () => {
    expect(LOCALES).toContain("ar");
    expect(resolveLocale("ar")).toBe("ar");
    expect(LOCALE_LABELS.ar).toBe("العربية");
  });

  it("writes Arabic right to left and every other locale left to right", () => {
    expect(localeDirection("ar")).toBe("rtl");
    for (const locale of LOCALES.filter((l) => l !== "ar")) {
      expect(localeDirection(locale)).toBe("ltr");
    }
  });
});

describe("Arabic catalog", () => {
  const t = createTranslator({ locale: "ar", messages: ar }) as unknown as (
    key: string,
    values?: Record<string, unknown>,
  ) => string;

  it("uses Arabic's own plural forms, not English's one/other", () => {
    const words = (count: number) =>
      t("shell.whatsNewModal.sectionCount", { count }).replace(/[\d٠-٩]/g, "").trim();
    // one, two, few (3-10), many (11-99) and other (100+) each read differently.
    expect(new Set([1, 2, 3, 11, 100].map(words)).size).toBe(5);
    expect(words(3)).toBe(words(10));
    expect(words(11)).toBe(words(99));
  });
});
