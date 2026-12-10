/**
 * Single source of truth for app navigation. Both the desktop sidebar and
 * the mobile nav consume these — the two surfaces must never diverge again.
 *
 * Repo IA: Overview and Chat unlabelled at the top, then four collapsible
 * groups by the question a reader brings: Understand (Docs, Architecture,
 * Knowledge Graph, Files), Code quality (Code Health, Refactoring, Production,
 * Tests, Security), People & History (Contributors, Commits, Decisions), and
 * Settings pinned last. Chat sits second because it is the fastest route to
 * an answer about anything below it, not because it is the second most
 * visited page.
 */

import {
  Activity,
  BarChart3,
  BookOpen,
  Boxes,
  DollarSign,
  FileText,
  FlaskConical,
  FolderTree,
  Gauge,
  GitCommitHorizontal,
  GitPullRequestArrow,
  GitMerge,
  HeartPulse,
  LayoutDashboard,
  Layers,
  Lightbulb,
  Link2,
  ListChecks,
  MessageSquare,
  ScanSearch,
  Settings,
  Shield,
  ShieldCheck,
  TextSearch,
  Users,
  Waypoints,
  Wrench,
} from "lucide-react";

export interface NavItem {
  /**
   * English label. Kept as the canonical value for non-visual uses — command
   * palette keyword matching and the `title`/aria fallback — so a translated
   * UI never changes what a search query has to match.
   */
  label: string;
  /** Message key under the `nav` namespace; what the UI actually renders. */
  labelKey: string;
  href: string;
  icon: React.ComponentType<{ className?: string }>;
  exact?: boolean;
}

export interface NavGroup {
  /** Stable id; keys the group's collapsed state in the sidebar. */
  id: string;
  /** Optional section label rendered above the items. Labelled groups collapse. */
  label?: string;
  /** Message key under `nav` for the group label. */
  labelKey?: string;
  items: NavItem[];
}

export const GLOBAL_NAV: NavItem[] = [
  { label: "Dashboard", labelKey: "dashboard", href: "/", icon: LayoutDashboard },
  { label: "Code search", labelKey: "codeSearch", href: "/search", icon: TextSearch },
  { label: "Settings", labelKey: "settings", href: "/settings", icon: Settings },
];

export const WORKSPACE_NAV: NavItem[] = [
  { label: "Overview", labelKey: "overview", href: "/workspace", icon: Layers, exact: true },
  { label: "System Map", labelKey: "systemMap", href: "/workspace/system-map", icon: Waypoints },
  { label: "Conformance", labelKey: "conformance", href: "/workspace/conformance", icon: ShieldCheck },
  { label: "Contracts", labelKey: "contracts", href: "/workspace/contracts", icon: Link2 },
  { label: "Co-Changes", labelKey: "coChanges", href: "/workspace/co-changes", icon: GitMerge },
  { label: "Workspace report", labelKey: "workspaceReport", href: "/workspace/report", icon: FileText },
  { label: "Setup", labelKey: "setup", href: "/workspace/setup", icon: ListChecks },
];

export function repoNavGroups(repoId: string): NavGroup[] {
  const base = `/repos/${repoId}`;
  return [
    {
      id: "start",
      items: [
        { label: "Overview", labelKey: "overview", href: `${base}/overview`, icon: Activity },
        { label: "Chat", labelKey: "chat", href: `${base}/chat`, icon: MessageSquare },
        { label: "Review", labelKey: "review", href: `${base}/review`, icon: GitPullRequestArrow },
      ],
    },
    {
      id: "understand",
      label: "Understand",
      labelKey: "groupUnderstand",
      items: [
        { label: "Docs", labelKey: "docs", href: `${base}/docs`, icon: BookOpen },
        { label: "Architecture", labelKey: "architecture", href: `${base}/architecture`, icon: Boxes },
        { label: "Knowledge Graph", labelKey: "knowledgeGraph", href: `${base}/knowledge-graph`, icon: ScanSearch },
        { label: "Files", labelKey: "files", href: `${base}/files`, icon: FolderTree },
      ],
    },
    {
      id: "quality",
      label: "Code quality",
      labelKey: "groupCodeQuality",
      items: [
        { label: "Code Health", labelKey: "codeHealth", href: `${base}/code-health`, icon: HeartPulse },
        { label: "Refactoring", labelKey: "refactoring", href: `${base}/refactoring`, icon: Wrench },
        { label: "Production", labelKey: "production", href: `${base}/production`, icon: Gauge },
        { label: "Tests", labelKey: "tests", href: `${base}/tests`, icon: FlaskConical },
        { label: "Security", labelKey: "security", href: `${base}/security`, icon: Shield },
      ],
    },
    {
      id: "people",
      label: "People & History",
      labelKey: "groupPeopleAndHistory",
      items: [
        { label: "Ownership", labelKey: "contributors", href: `${base}/owners`, icon: Users },
        { label: "Commits", labelKey: "commits", href: `${base}/commits`, icon: GitCommitHorizontal },
        { label: "Decisions", labelKey: "decisions", href: `${base}/decisions`, icon: Lightbulb },
      ],
    },
    {
      id: "settings",
      label: "Settings",
      labelKey: "groupSettings",
      items: [
        { label: "Stats", labelKey: "stats", href: `${base}/stats`, icon: BarChart3 },
        { label: "Usage & savings", labelKey: "usageAndSavings", href: `${base}/costs`, icon: DollarSign },
        { label: "Settings", labelKey: "settings", href: `${base}/settings`, icon: Settings },
      ],
    },
  ];
}

/** Flat repo nav list (command palette, breadcrumb fallbacks, …). */
export function repoNavItems(repoId: string): NavItem[] {
  return repoNavGroups(repoId).flatMap((g) => g.items);
}

export function isNavItemActive(item: NavItem, pathname: string): boolean {
  if (item.exact) return pathname === item.href;
  return pathname === item.href || pathname.startsWith(`${item.href}/`);
}

/**
 * Whether a sidebar row shows as the current page. The Setup entry opens a
 * Setup page that is also a Settings tab, so while it is open the Settings
 * row above it (global, or the repository's) stays quiet: one row is marked.
 */
export function isSidebarItemActive(item: NavItem, pathname: string, setupHref: string): boolean {
  if (item.labelKey === "settings" && pathname === setupHref) return false;
  return isNavItemActive(item, pathname);
}

/**
 * Repo settings tabs that report a view of their own rather than `settings`:
 * each is a step of the setup ladder, so its visits are worth telling apart.
 */
export const REPO_SUB_VIEWS: readonly { path: string; labelKey: string }[] = [
  { path: "settings/setup", labelKey: "setup" },
  { path: "settings/plugins", labelKey: "plugins" },
];

/**
 * The anonymous view id for *pathname*: the nav entry it sits under, scoped by
 * the list it belongs to (`global.settings`, `workspace.contracts`,
 * `repo.codeHealth`), or a repo sub-view (`repo.setup`). `null` off the nav.
 * Never carries the repo id or a path.
 */
export function viewIdFor(pathname: string): string | null {
  const repo = /^\/repos\/([^/]+)/.exec(pathname);
  const sub = repo
    ? REPO_SUB_VIEWS.find((v) => {
        const href = `${repo[0]}/${v.path}`;
        return pathname === href || pathname.startsWith(`${href}/`);
      })
    : undefined;
  if (sub) return `repo.${sub.labelKey}`;
  const [scope, items] = repo
    ? ["repo", repoNavItems(repo[1]!)]
    : pathname === "/workspace" || pathname.startsWith("/workspace/")
      ? ["workspace", WORKSPACE_NAV]
      : ["global", GLOBAL_NAV];
  const item = items.find((i) => isNavItemActive(i, pathname));
  return item ? `${scope}.${item.labelKey}` : null;
}

/**
 * The home entry in workspace mode. "/" redirects to the workspace overview
 * there, so a separate Dashboard row named a second destination that was the
 * same page; the overview takes the home row, and the workspace group below
 * does not repeat it.
 */
export const WORKSPACE_HOME: NavItem = {
  label: "Workspace overview",
  labelKey: "workspaceOverview",
  href: "/workspace",
  icon: Layers,
  exact: true,
};

/** The global rows: Dashboard standalone, the workspace overview in workspace mode. */
export function globalNav(isWorkspace: boolean): NavItem[] {
  return isWorkspace
    ? GLOBAL_NAV.map((item) => (item.labelKey === "dashboard" ? WORKSPACE_HOME : item))
    : GLOBAL_NAV;
}

/**
 * The workspace group's own rows. The overview is the home row above it, so
 * it does not repeat here. Workspace setup shows here only while the Setup
 * entry above is a repository's: with none active that entry is Workspace
 * setup itself (see `useSetupEntry`). `WORKSPACE_NAV` keeps both, for view ids.
 */
export function workspaceGroupNav(setupEntryLabelKey: string): NavItem[] {
  return WORKSPACE_NAV.filter((item) => item.labelKey !== "overview")
    .filter((item) => item.labelKey !== "setup" || setupEntryLabelKey === "repoSetup")
    .map((item) => (item.labelKey === "setup" ? { ...item, labelKey: "workspaceSetup" } : item));
}
