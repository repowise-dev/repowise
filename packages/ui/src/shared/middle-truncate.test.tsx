import { describe, expect, it } from "vitest";
import { render } from "@testing-library/react";

import { MiddleTruncate, splitTail } from "./middle-truncate";

describe("splitTail", () => {
  it("leaves short names whole", () => {
    expect(splitTail("repowise")).toEqual(["repowise", ""]);
    expect(splitTail("hosted-backend")).toEqual(["hosted-backend", ""]);
  });

  it("keeps the distinguishing suffix of similar names", () => {
    expect(splitTail("acme-payments-service-production")).toEqual([
      "acme-payments-service",
      "-production",
    ]);
    expect(splitTail("acme-payments-service-staging")).toEqual([
      "acme-payments-service",
      "-staging",
    ]);
  });

  it("takes as many trailing segments as fit", () => {
    expect(splitTail("platform-ingest-worker-eu-west")).toEqual([
      "platform-ingest-worker",
      "-eu-west",
    ]);
  });

  it("falls back to the last characters without a nearby separator", () => {
    expect(splitTail("acme-PaymentsServiceProduction")).toEqual([
      "acme-PaymentsServicePr",
      "oduction",
    ]);
  });

  it("always reassembles the full name", () => {
    for (const name of [
      "a",
      "repowise-hosted-frontend",
      "my_long_repository_name_v2",
      "org.example.service.api",
      "trailing-separator-name-",
      "x".repeat(80),
    ]) {
      expect(splitTail(name).join("")).toBe(name);
    }
  });
});

describe("MiddleTruncate", () => {
  it("renders the full text in order", () => {
    const { container } = render(
      <MiddleTruncate text="acme-payments-service-production" />,
    );
    expect(container.textContent).toBe("acme-payments-service-production");
  });
});
