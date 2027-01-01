import { createTranslator } from "next-intl";
import { expect, it } from "vitest";
import { BRIEFING_TEXT_KEYS, briefingEnglish, type BriefingText } from "@repowise-dev/ui/overview";
import en from "../../../messages/en.json";
import zhCN from "../../../messages/zh-CN.json";

const words = (locale: string, messages: typeof en) =>
  createTranslator({ locale, messages, namespace: "overview.since" }) as unknown as BriefingText;
const values = (count: number) => ({ count, shown: "7", total: "9", checked: "3", eligible: "8", partial: "2", read: "4", name: "core", reason: "why", date: "May 1, 2026" });

it("the shared card's English is this app's English, one and many", () => {
  const t = words("en", en);
  for (const key of BRIEFING_TEXT_KEYS) {
    for (const count of [1, 1200]) {
      // Counts beside `read` arrive formatted.
      const v = values(count);
      expect([key, briefingEnglish(key, v)]).toEqual([key, t(key, v)]);
    }
  }
});

it("every word of the shared card is translated", () => {
  const t = words("zh-CN", zhCN as unknown as typeof en);
  for (const key of BRIEFING_TEXT_KEYS) expect(t(key, values(2))).toMatch(/[\u4e00-\u9fff]/);
});
