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

const starts = (kind: string, count: number, ...names: string[]) =>
  ({ kind, names, count }) as OverviewStarts;

it.each([
  ["en", ["Starts from api, web, and 3 more", "Starts from 1 route", "Starts from 1,200 commands"]],
  ["zh-CN", ["启动入口：api、web和另外 3 个", "启动入口：1 个路由", "启动入口：1,200 个命令"]],
])("says in %s what starts the code", async (locale, said) => {
  at.locale = locale;
  const { model } = await overviewBodyCopy();
  const say = model!.howItWorksStarts!;
  expect([
    say(starts("program", 5, "api", "web", "jobs")),
    say(starts("route", 1, "GET /a")),
    say(starts("command", 1200, "app a")),
  ]).toEqual(said);
  expect(say(null)).not.toMatch(/\d|Starts from|启动入口/);
});
