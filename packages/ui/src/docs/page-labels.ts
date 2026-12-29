// Display labels for wiki pages — replace raw graph ids with derived names.
//
// Generation titles can carry raw graph ids ("Module: community-207"), so the
// label is derived client-side instead of leaking one. metadata.derived_label, when present, always wins
// (future-proofing for generation-side labels).
//
// This lives apart from the tree component because the breadcrumb trail
// (`doc-nav.ts`, framework-neutral) needs the same labels and must not pull in
// React to get them.

import type { DocPageSummary } from "@repowise-dev/types/docs";

export const RAW_GRAPH_ID = /^community[-_\s]?\d+$/i;

// Page types whose target_path is a real file. Everything else is named by its
// title (or, for module / layer pages, the label derived from it): an
// overview's path is the repo name and an onboarding page's is a slot, and
// neither reads as a row label.
const PATH_NAMED_TYPES = new Set(["file_page", "api_contract", "infra_page"]);

/**
 * What a page is called in a tree row or a breadcrumb, given the page it hangs
 * off. A file under its module is named relative to it, so three files called
 * index.py in different resolver directories stay distinguishable.
 */
export function treeLabel(
  page: DocPageSummary,
  parent: DocPageSummary | undefined,
): string {
  const path = page.target_path;
  if (page.page_type === "symbol_spotlight" && path.includes("::")) {
    // "path/to/file.py::Symbol" — the file is the parent row, so the symbol is
    // the only part that carries information here.
    return path.split("::")[1] || page.title;
  }
  if (!path || !PATH_NAMED_TYPES.has(page.page_type)) return displayLabel(page);
  const parentPath = parent?.target_path;
  if (parentPath && path.startsWith(parentPath + "/")) {
    return path.slice(parentPath.length + 1);
  }
  return path.split("/").pop() || path;
}

export function displayLabel(page: DocPageSummary): string {
  const metaLabel = page.metadata?.["derived_label"];
  if (typeof metaLabel === "string" && metaLabel) return metaLabel;
  // The short, correctly cased label the server derives for outline pages
  // ("CLI" for a page stored as "Cli Overview"). The page's heading keeps
  // its full title.
  if (page.nav_title) return page.nav_title;

  if (page.page_type === "module_page") {
    const name = page.title.replace(/^Module:\s*/i, "");
    if (name && !RAW_GRAPH_ID.test(name)) return name;
    const fallback = page.target_path.split("/").pop() ?? page.target_path;
    return RAW_GRAPH_ID.test(fallback) ? page.title : fallback;
  }
  if (page.page_type === "layer_page") return page.title.replace(/^Layer:\s*/i, "");
  return page.title;
}
