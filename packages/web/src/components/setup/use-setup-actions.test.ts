import { describe, expect, it } from "vitest";
import type { ActionsResponse, NextAction } from "@repowise-dev/types/actions";
import { errorsTrackerOf } from "./use-setup-actions";

const row = (over: Partial<NextAction>) => ({ rule: "plugin_suggested", surface: "setup", plugin: null, ...over }) as NextAction;
const view = (actions: NextAction[]) =>
  ({ horizons: { week: { actions, total: actions.length, hidden: 0, by_tier: {} } } }) as unknown as ActionsResponse;

describe("errorsTrackerOf", () => {
  it("reads the error tracker from the plugin step's id, never its title", () => {
    expect(errorsTrackerOf(view([row({ plugin: "postgres" }), row({ plugin: "sentry", surface: "performance" })]))).toBe("sentry");
    expect(errorsTrackerOf(view([row({ plugin: "postgres", title: "Connect production errors from Sentry" })]))).toBeNull();
    expect(errorsTrackerOf(view([]))).toBeNull();
    expect(errorsTrackerOf(null)).toBeNull();
  });
});
