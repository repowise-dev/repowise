import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { ZoomBreadcrumb, type ZoomBreadcrumbProps } from "../../src/zoom/zoom-breadcrumb";

const node = (id: string) => ({ id, name: id, path: id }) as unknown as ZoomBreadcrumbProps["chain"][number];

describe("ZoomBreadcrumb", () => {
  it("shows nothing at the root, where there is nowhere to go back to", () => {
    const { container } = render(<ZoomBreadcrumb chain={[node("repo")]} onCrumb={() => {}} />);
    expect(container.firstChild).toBeNull();
  });

  it("leads back to the root from a node inside it", () => {
    const onCrumb = vi.fn();
    render(<ZoomBreadcrumb chain={[node("repo"), node("core")]} onCrumb={onCrumb} />);
    fireEvent.click(screen.getByRole("button", { name: "repo" }));
    expect(onCrumb).toHaveBeenCalledWith("repo");
  });
});
