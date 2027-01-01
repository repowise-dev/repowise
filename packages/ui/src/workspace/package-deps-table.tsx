"use client";

import { Badge } from "../ui/badge";
import { EmptyState } from "../shared/empty-state";
import { VirtualizedTable } from "../shared/virtualized-table";
import type { WorkspacePackageDepEntry } from "@repowise-dev/types/workspace";

interface PackageDepsTableProps {
  deps: WorkspacePackageDepEntry[];
}

// Column-priority hide classes, mirroring the shared ResponsiveTable scale:
// priority 2 hides below md (768px), priority 3 hides below lg (1024px). The
// always-visible columns (priority 1) carry no hide class.
const HIDE_BELOW_MD = "max-md:hidden";

/** The detector's `kind`: which manifest named the package, and how. */
const KIND_WORDS: Record<string, string> = {
  npm_package: "npm package",
  npm_local_path: "npm package, by folder path",
  npm_workspace: "npm workspace folder",
  pip_package: "Python package",
  pip_path: "Python package, by folder path",
  composer_package: "Composer package",
  composer_path: "Composer package, by folder path",
  cargo_path: "Rust crate, by folder path",
  go_replace: "Go module, by a replace line",
  dotnet_project_ref: ".NET project reference",
  dotnet_nuget_internal: "NuGet package",
  maven_coordinate: "Maven package",
  cmake_path: "CMake folder path",
};

/** The detector's `resolution_basis`: why the package is that repo's. */
const BASIS_WORDS: Record<string, string> = {
  unique_workspace_package_name: "Only one repo here has a package with this name",
  unique_workspace_coordinate: "Only one repo here has a package with this group and name",
};

/** A value newer than the list still reads as words. */
function inWords(words: Record<string, string>, value: string): string {
  return (Object.hasOwn(words, value) && words[value]) || value.replaceAll("_", " ");
}

function PackageKind({ dep }: { dep: WorkspacePackageDepEntry }) {
  return (
    <>
      <span title={dep.kind}>{inWords(KIND_WORDS, dep.kind)}</span>
      {dep.resolution_basis ? (
        <span className="block text-[var(--color-text-tertiary)]" title={dep.resolution_basis}>
          {inWords(BASIS_WORDS, dep.resolution_basis)}
        </span>
      ) : null}
    </>
  );
}

export function PackageDepsTable({ deps }: PackageDepsTableProps) {
  if (deps.length === 0) {
    return (
      <EmptyState
        title="No cross-repo package dependencies"
        description="No manifest in this workspace depends on a sibling repo's package."
      />
    );
  }

  const header = (
    <tr>
      <th className="px-3 py-2 text-left font-normal">Source</th>
      <th className="px-3 py-2 text-left font-normal">Target</th>
      <th className={`px-3 py-2 text-left font-normal ${HIDE_BELOW_MD}`}>Manifest</th>
      <th className={`px-3 py-2 text-left font-normal ${HIDE_BELOW_MD}`}>Kind</th>
    </tr>
  );

  const renderRow = (d: WorkspacePackageDepEntry) => (
    <tr className="border-t border-[var(--color-table-divider)] hover:bg-[var(--color-bg-elevated)]">
      <td className="px-3 py-2 text-left">
        <Badge variant="default" className="text-xs">
          {d.source_repo}
        </Badge>
      </td>
      <td className="px-3 py-2 text-left">
        <Badge variant="default" className="text-xs">
          {d.target_repo}
        </Badge>
        {d.target_package ? (
          <span
            className="mt-1 block max-w-[260px] truncate font-mono text-xs text-[var(--color-text-secondary)]"
            title={d.target_package}
          >
            {d.target_package}
          </span>
        ) : null}
        {/* The Kind column is hidden on a phone: its words move here. */}
        <span className="mt-1 block text-xs text-[var(--color-text-secondary)] md:hidden">
          <PackageKind dep={d} />
        </span>
      </td>
      <td
        className={`px-3 py-2 text-left font-mono text-xs text-[var(--color-text-secondary)] max-w-[280px] ${HIDE_BELOW_MD}`}
      >
        <span className="block truncate" title={d.source_manifest}>
          {d.source_manifest}
        </span>
      </td>
      <td
        className={`px-3 py-2 text-left text-xs text-[var(--color-text-secondary)] ${HIDE_BELOW_MD}`}
      >
        <PackageKind dep={d} />
      </td>
    </tr>
  );

  return (
    <VirtualizedTable<WorkspacePackageDepEntry>
      rows={deps}
      rowKey={(d) =>
        `${d.source_repo}|${d.target_repo}|${d.source_manifest}|${d.kind}|${d.target_package ?? ""}|${d.target_manifest ?? ""}`
      }
      header={header}
      renderRow={renderRow}
      aria-label="Cross-repo package dependencies"
    />
  );
}
