import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";

import { NextStepCard, nextStep, remoteWebUrl } from "../../src/overview";

describe("nextStep", () => {
  it("offers the agent until that rung is done, then sync while it is open, then nothing", () => {
    expect(nextStep({ agentConnected: false, syncOpen: true })).toBe("agent");
    expect(nextStep({ agentConnected: true, syncOpen: true })).toBe("sync");
    expect(nextStep({ agentConnected: true, syncOpen: false })).toBeNull();
    // A host that cannot tell skips the agent step rather than nag.
    expect(nextStep({ agentConnected: null, syncOpen: false })).toBeNull();
  });
});

describe("NextStepCard", () => {
  const hrefs = { agentHref: "/r/setup#agent", syncHref: "/r/setup#sync" };

  it("is step 1 of 2 with the agent link, and names what follows", () => {
    render(<NextStepCard step="agent" syncOpen agentConnected={false} {...hrefs} />);
    expect(screen.getByText("Step 1 of 2")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Connect agent" })).toHaveAttribute("href", "/r/setup#agent");
    expect(screen.getByText("Then: turn on sync")).toBeInTheDocument();
  });

  it("copies the host's prompt in place, with its setup page as the quiet way", () => {
    render(<NextStepCard step="agent" syncOpen agentConnected={false} agentPrompt={() => "Connect it"} {...hrefs} />);
    expect(screen.getByRole("button", { name: "Copy prompt" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Connect agent" })).toHaveAttribute("href", "/r/setup#agent");
  });

  it("asks for a restart and a question once an agent is connected and has not called", () => {
    render(<NextStepCard step="agent" agentWaiting syncOpen={false} agentConnected={false} {...hrefs} />);
    expect(screen.getByRole("heading", { name: "Ask your agent about this repo" })).toBeInTheDocument();
    expect(screen.getByText(/Restart it to load the repowise tools/)).toBeInTheDocument();
    expect(screen.queryByText("Connect agent")).toBeNull();
    expect(screen.queryByText("Step 1 of 2")).toBeNull();
  });

  it("offers sync as step 2 of 2, and renders nothing once both essentials are done", () => {
    const { rerender, container } = render(<NextStepCard step="sync" syncOpen agentConnected {...hrefs} />);
    expect(screen.getByText("Step 2 of 2")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Turn on sync" })).toHaveAttribute("href", "/r/setup#sync");
    rerender(<NextStepCard step={null} syncOpen={false} agentConnected {...hrefs} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("remoteWebUrl", () => {
  it("reads https, scp-style and ssh remotes as the page they open, without credentials", () => {
    const want = { label: "github.com/acme/web", href: "https://github.com/acme/web" };
    expect(remoteWebUrl("https://token@github.com/acme/web.git")).toEqual(want);
    expect(remoteWebUrl("git@github.com:acme/web.git")).toEqual(want);
    expect(remoteWebUrl("ssh://git@github.com:22/acme/web")).toEqual(want);
    expect(remoteWebUrl("C:\Users\me\web")).toBeNull();
    expect(remoteWebUrl(null)).toBeNull();
  });
});
