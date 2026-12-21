import { afterEach, describe, expect, it } from "vitest";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

import { OverviewSection } from "../../src/overview/section.js";
import { indexFreshness } from "../../src/overview/repo-identity-header.js";

describe("OverviewSection, folded", () => {
  afterEach(() => {
    window.location.hash = "";
  });

  it("keeps the heading out of any <summary>, with a disclosure button inside it", () => {
    const { container } = render(
      <OverviewSection title="Everything we found" collapsible defaultOpen={false} hint="12 areas">
        <p>Body</p>
      </OverviewSection>,
    );
    expect(container.querySelector("summary")).toBeNull();
    const heading = screen.getByRole("heading", { level: 2, name: "Everything we found" });
    const toggle = within(heading).getByRole("button", { name: "Everything we found" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    // The body stays in the document while folded, findable by the browser's
    // find-in-page, and the button names it.
    const body = document.getElementById(toggle.getAttribute("aria-controls")!);
    expect(body).toHaveAttribute("hidden", "until-found");
    expect(container.querySelector("section")).toHaveAttribute("data-open", "false");
    expect(body).toHaveTextContent("Body");
    // The hint sits beside the heading, outside its name.
    expect(screen.getByText("12 areas").closest("h2")).toBeNull();

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(body).not.toHaveAttribute("hidden");
    expect(container.querySelector("section")).toHaveAttribute("data-open", "true");
  });

  it("opens when find-in-page matches text inside it", () => {
    render(
      <OverviewSection title="Everything we found" collapsible defaultOpen={false}>
        <p>Needle</p>
      </OverviewSection>,
    );
    const toggle = screen.getByRole("button", { name: "Everything we found" });
    const body = document.getElementById(toggle.getAttribute("aria-controls")!)!;
    act(() => {
      body.dispatchEvent(new Event("beforematch"));
    });
    expect(toggle).toHaveAttribute("aria-expanded", "true");
  });

  it("opens when the page lands on its anchor", () => {
    window.location.hash = "#inventory";
    render(
      <OverviewSection title="Everything we found" id="inventory" collapsible defaultOpen={false}>
        <p>Body</p>
      </OverviewSection>,
    );
    expect(screen.getByRole("button", { name: "Everything we found" })).toHaveAttribute("aria-expanded", "true");
  });

  it("renders a plain heading when not foldable", () => {
    render(
      <OverviewSection title="Explore this codebase">
        <p>Body</p>
      </OverviewSection>,
    );
    const heading = screen.getByRole("heading", { level: 2, name: "Explore this codebase" });
    expect(within(heading).queryByRole("button")).toBeNull();
  });
});

describe("indexFreshness", () => {
  it("separates current, behind and could-not-tell", () => {
    expect(indexFreshness({ index_behind: false })).toBe("current");
    expect(indexFreshness({ index_behind: true })).toBe("behind");
    expect(indexFreshness({ index_behind: null })).toBe("unknown");
    // A server that does not send the field never reads as current.
    expect(indexFreshness({})).toBe("unknown");
  });
});
