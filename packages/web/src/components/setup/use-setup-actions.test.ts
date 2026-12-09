import { describe, expect, it } from "vitest";
import { errorsTrackerOf } from "./use-setup-actions";

describe("errorsTrackerOf", () => {
  it("names the tracker the error step asks to connect, and nothing for any other step", () => {
    expect(errorsTrackerOf({ title: "Connect production errors from Sentry" })).toBe("Sentry");
    expect(errorsTrackerOf({ title: "Connect production errors from OpenTelemetry" })).toBe(
      "OpenTelemetry",
    );
    expect(errorsTrackerOf({ title: "Connect the profile at `prof.pprof`" })).toBeNull();
    expect(errorsTrackerOf(null)).toBeNull();
  });
});
