import { describe, expect, it } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import type { CloudEvent } from "@repowise-dev/types/events";
import { CommitEvents } from "../../src/commits/commit-events.js";

function event(id: string, kind: string, severity: string, component = ""): CloudEvent {
  return {
    id,
    data: { "repowise.kind": kind, "repowise.severity": severity, "repowise.component": component },
  } as unknown as CloudEvent;
}

describe("CommitEvents", () => {
  it("renders nothing for a quiet commit", () => {
    const { container } = render(<CommitEvents events={[]} />);
    expect(container.firstChild).toBeNull();
  });

  it("names each event, its component and its severity in words", () => {
    render(
      <CommitEvents
        events={[event("1", "contract_broken", "high", "server"), event("2", "test_reach_drop", "info")]}
      />,
    );
    expect(screen.getByText("Contract with consumers disappeared")).toBeInTheDocument();
    expect(screen.getByText("server")).toBeInTheDocument();
    expect(screen.getByText("high")).toBeInTheDocument();
    // No component: the whole repository; info carries no severity mark.
    expect(screen.getByText("Whole repository")).toBeInTheDocument();
    expect(screen.queryByText("info")).toBeNull();
  });

  it("names the file of a file-level event", () => {
    const security = {
      id: "3",
      data: {
        "repowise.kind": "security_finding_introduced",
        "repowise.severity": "high",
        evidence: { file: "app/config.py", line: 7 },
      },
    } as unknown as CloudEvent;
    render(<CommitEvents events={[security]} />);
    expect(screen.getByText("High security finding appeared")).toBeInTheDocument();
    expect(screen.getByText("app/config.py")).toBeInTheDocument();
    expect(screen.queryByText("Whole repository")).toBeNull();
  });

  it("folds past ten events and says how many there are", () => {
    render(
      <CommitEvents
        events={Array.from({ length: 25 }, (_, i) => event(String(i), "health_regression", "medium", `file${i}`))}
      />,
    );
    expect(screen.getAllByText("Health regressed")).toHaveLength(10);
    fireEvent.click(screen.getByRole("button", { name: "Show all 25" }));
    expect(screen.getAllByText("Health regressed")).toHaveLength(25);
  });

  it("takes the host's words", () => {
    render(
      <CommitEvents
        events={[event("1", "bus_factor_drop", "low", "core")]}
        labels={{ title: "T", kind: () => "K", severity: () => "S" }}
      />,
    );
    expect(screen.getByText("T")).toBeInTheDocument();
    expect(screen.getByText("K")).toBeInTheDocument();
    expect(screen.getByText("S")).toBeInTheDocument();
  });
});
