import { describe, expect, it } from "vitest";
import type { NextAction } from "@repowise-dev/types/generated/http";
import { errorsTrackerOf } from "./use-setup-actions";

const row = (over: Partial<NextAction>) =>
  ({ rule: "plugin_suggested", surface: "setup", plugin: null, ...over }) as NextAction;
const CATALOG = { sentry: { title: "Sentry" }, postgres: { title: "Postgres" } };

describe("errorsTrackerOf", () => {
  it("names the tracker from the plugin step's id and the catalog, never the row's title", () => {
    expect(
      errorsTrackerOf([row({ plugin: "postgres" }), row({ plugin: "sentry", surface: "performance" })], CATALOG),
    ).toBe("Sentry");
    // A catalog the server does not send yet: the id itself.
    expect(errorsTrackerOf([row({ plugin: "opentelemetry", surface: "performance" })], CATALOG)).toBe(
      "opentelemetry",
    );
    expect(
      errorsTrackerOf([row({ plugin: "postgres", title: "Connect production errors from Sentry" })], CATALOG),
    ).toBeNull();
    expect(errorsTrackerOf([], CATALOG)).toBeNull();
    expect(errorsTrackerOf(undefined, undefined)).toBeNull();
  });
});
