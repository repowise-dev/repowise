import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import type { WorkspacePackageDepEntry } from "@repowise-dev/types/workspace";
import { PackageDepsTable } from "../../src/workspace/package-deps-table.js";

function dep(
  overrides: Partial<WorkspacePackageDepEntry> = {},
): WorkspacePackageDepEntry {
  return {
    source_repo: "web-app",
    source_manifest: "package.json",
    target_repo: "shared-lib",
    target_package: "@acme/shared",
    kind: "dependency",
    ...overrides,
  };
}

describe("PackageDepsTable (virtualized)", () => {
  it("renders a row per dependency with key cells", () => {
    const deps = [
      dep(),
      dep({
        source_repo: "api",
        source_manifest: "pyproject.toml",
        target_repo: "core",
        kind: "devDependency",
      }),
    ];
    render(<PackageDepsTable deps={deps} />);
    expect(screen.getByText("web-app")).toBeInTheDocument();
    expect(screen.getByText("shared-lib")).toBeInTheDocument();
    expect(screen.getByText("package.json")).toBeInTheDocument();
    expect(screen.getAllByText("dependency").length).toBeGreaterThan(0);
    expect(screen.getByText("pyproject.toml")).toBeInTheDocument();
    expect(screen.getAllByText("devDependency").length).toBeGreaterThan(0);
  });

  it("shows the empty state when there are no deps", () => {
    render(<PackageDepsTable deps={[]} />);
    expect(
      screen.getByText(/no cross-repo package dependencies/i),
    ).toBeInTheDocument();
  });

  it("shows the kind and its evidence in words, under the package name on a phone", () => {
    render(
      <PackageDepsTable
        deps={[
          dep({
            source_manifest: "app/pom.xml",
            target_package: "com.acme:shared",
            kind: "maven_coordinate",
            resolution_basis: "unique_workspace_coordinate",
          }),
        ]}
      />,
    );

    expect(screen.getByText("com.acme:shared")).toBeInTheDocument();
    const kinds = screen.getAllByText("Maven package");
    expect(kinds).toHaveLength(2);
    expect(kinds[0]!.closest("td")).toHaveTextContent("com.acme:shared");
    expect(kinds[0]!.parentElement!.className).toContain("md:hidden");
    expect(screen.getAllByText("Only one repo here has a package with this group and name")).toHaveLength(2);
    expect(screen.queryByText(/_coordinate/)).toBeNull();
  });

  it("reads a kind it does not know as words", () => {
    render(<PackageDepsTable deps={[dep({ kind: "bazel_module_ref" })]} />);
    expect(screen.getAllByText("bazel module ref").length).toBeGreaterThan(0);
  });

  it("keeps distinct Maven artifacts as distinct virtual rows", () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    render(
      <PackageDepsTable
        deps={[
          dep({
            source_manifest: "app/pom.xml",
            target_package: "com.acme:shared-one",
            target_manifest: "shared-one/pom.xml",
            kind: "maven_coordinate",
          }),
          dep({
            source_manifest: "app/pom.xml",
            target_package: "com.acme:shared-two",
            target_manifest: "shared-two/pom.xml",
            kind: "maven_coordinate",
          }),
        ]}
      />,
    );

    const warnings = consoleError.mock.calls.flat().join(" ");
    consoleError.mockRestore();
    expect(screen.getByText("com.acme:shared-one")).toBeInTheDocument();
    expect(screen.getByText("com.acme:shared-two")).toBeInTheDocument();
    expect(warnings).not.toContain("same key");
  });
});
