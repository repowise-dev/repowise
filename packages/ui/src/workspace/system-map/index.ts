/**
 * The system page's public surface: the page, its words, its URL state, its
 * view model, and the types of the loaders a host passes.
 */

export { SystemPage, type SystemPageProps } from "./system-page";
export type { SystemPageHost } from "./system-answers";
export { SYSTEM_PAGE_COPY, type SystemPageCopy } from "./page-copy";
export { WHOLE_SYSTEM, parseSystemPage, writeSystemPage, type SystemPageState } from "./page-state";
export { countView } from "./connections";
export { buildView } from "./run-view";
export { buildSystemView, folderBeside, labeller, type SystemView } from "./system-view";
export type { LoadImpact } from "./use-impact";
export type { ContractRef, LinksBetweenOptions, LoadLinksBetween } from "./link-evidence";
export type { SystemMapRouteLink, SystemMapRouteLoader } from "./search-index";
