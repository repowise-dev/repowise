import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

import { NextStepCard, docsWanted, nextStep, remoteWebUrl } from "../../src/overview";

describe("nextStep", () => {
  it("offers the agent until one is connected, then docs while most pages lack prose, then nothing", () => {
    expect(nextStep({ agentConnected: false, docsWanted: true })).toBe("agent");
    expect(nextStep({ agentConnected: true, docsWanted: true })).toBe("docs");
    expect(nextStep({ agentConnected: true, docsWanted: false })).toBeNull();
    // A host that cannot tell skips the agent step rather than nag.
    expect(nextStep({ agentConnected: null, docsWanted: false })).toBeNull();
    expect(docsWanted(100, 0)).toBe(true);
    expect(docsWanted(100, 49)).toBe(true);
    expect(docsWanted(100, 50)).toBe(false);
    expect(docsWanted(100, undefined)).toBe(false);
  });
});

describe("NextStepCard", () => {
  it("is step 1 of 2 with the agent link, and names what follows", () => {
    render(
      <NextStepCard
        step="agent"
        docsNext
        agentConnected={false}
        pagesFromIndex={900}
        agent={{ href: "/r/settings/setup" }}
        onWriteDocs={vi.fn()}
      />,
    );
    expect(screen.getByText("Step 1 of 2")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Connect agent" })).toHaveAttribute("href", "/r/settings/setup");
    expect(screen.getByText("Then: write the docs with a model")).toBeInTheDocument();
  });

  it("opens the model sheet for the docs step and renders nothing when every step is done", () => {
    const onWriteDocs = vi.fn();
    const { rerender, container } = render(
      <NextStepCard
        step="docs"
        docsNext
        agentConnected
        pagesFromIndex={900}
        agent={{ href: "/r" }}
        onWriteDocs={onWriteDocs}
      />,
    );
    expect(screen.getByText("Agent connected")).toBeInTheDocument();
    expect(screen.getByText(/900 pages are built from the index/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Write with a model" }));
    expect(onWriteDocs).toHaveBeenCalledOnce();
    rerender(
      <NextStepCard step={null} docsNext={false} agentConnected pagesFromIndex={0} agent={{ href: "/r" }} onWriteDocs={vi.fn()} />,
    );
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
