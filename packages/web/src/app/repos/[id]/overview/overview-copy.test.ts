import { createTranslator } from "next-intl";
import { expect, it, vi } from "vitest";
import type { OverviewStarts } from "@repowise-dev/types/overview";
import en from "../../../../../messages/en.json";
import zhCN from "../../../../../messages/zh-CN.json";
import { overviewBodyCopy } from "./overview-copy";

const at = vi.hoisted(() => ({ locale: "en" }));
vi.mock("next-intl/server", () => ({
  getLocale: async () => at.locale,
  getTranslations: async (namespace: string) =>
    createTranslator({ locale: at.locale, messages: at.locale === "en" ? en : zhCN, namespace } as never),
}));

const starts = (programs: string[], ...kinds: [kind: string, count: number][]) =>
  ({ programs, kinds: kinds.map(([kind, count]) => ({ kind, count })) }) as OverviewStarts;

it.each([
  ["en", ["Starts from api, web, and jobs", "Starts from 14 programs and 1,200 HTTP routes", "Starts from 1 command"]],
  ["zh-CN", ["启动入口：api、web和jobs", "启动入口：14 个程序和1,200 个 HTTP 路由", "启动入口：1 个命令"]],
])("says in %s what starts the code", async (locale, said) => {
  at.locale = locale;
  const { model } = await overviewBodyCopy();
  const say = model!.howItWorksStarts!;
  expect([
    say(starts(["api", "web", "jobs"], ["program", 3], ["route", 9])),
    say(starts([], ["program", 14], ["route", 1200])),
    say(starts([], ["command", 1])),
  ]).toEqual(said);
  expect(say(null)).not.toMatch(/\d|Starts from|启动入口/);
});
