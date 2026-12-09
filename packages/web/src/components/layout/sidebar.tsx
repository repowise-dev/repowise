"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useTranslations } from "next-intl";
import { BrandLogo } from "./brand-logo";
import {
  ChevronDown,
  ChevronRight,
  Circle,
  ListChecks,
  PanelLeft,
  Search,
} from "lucide-react";
import { cn } from "@/lib/utils/cn";
import {
  GLOBAL_NAV,
  WORKSPACE_NAV,
  repoNavGroups,
  isSidebarItemActive,
  type NavItem,
} from "./nav-items";
import { ScrollArea } from "@repowise-dev/ui/ui/scroll-area";
import { Separator } from "@repowise-dev/ui/ui/separator";
import { Tooltip, TooltipContent, TooltipTrigger } from "@repowise-dev/ui/ui/tooltip";
import { ThemeToggle } from "@repowise-dev/ui/shared/theme-toggle";
import { MiddleTruncate } from "@repowise-dev/ui/shared/middle-truncate";
import { AddRepoDialog } from "@/components/repos/add-repo-dialog";
import { NAV_ROW_ACTIVE, NAV_ROW_IDLE, NavGroupList } from "./nav-group-list";
import { VersionFooter } from "./version-footer";
import { NewMark, useNavNewMark } from "./new-mark";
import { FeedbackButton } from "./feedback-button";
import { LanguageSwitcher } from "./language-switcher";
import {
  SetupProgressMark,
  SetupRingBadge,
  useSetupEntry,
  useSetupProgressText,
} from "@/components/setup/setup-entry";
import type { RepoResponse, WorkspaceResponse } from "@/lib/api/types";

interface SidebarProps {
  repos?: RepoResponse[];
  activeRepoId?: string;
  workspace?: WorkspaceResponse | null;
  /**
   * The repo list could not be fetched, as opposed to being genuinely empty.
   * Without this the two render identically and a user whose API is down gets
   * invited to onboard.
   */
  reposUnavailable?: boolean;
}

export function Sidebar({
  repos = [],
  activeRepoId,
  workspace,
  reposUnavailable = false,
}: SidebarProps) {
  const t = useTranslations("nav");
  const ts = useTranslations("shell");
  const isWorkspace = workspace?.is_workspace ?? false;
  const pathname = usePathname();
  const derivedActiveRepoId = React.useMemo(() => {
    if (activeRepoId) return activeRepoId;
    const m = pathname?.match(/^\/repos\/([^/]+)/);
    return m ? m[1] : undefined;
  }, [activeRepoId, pathname]);
  const [expandedRepos, setExpandedRepos] = React.useState<Set<string>>(
    derivedActiveRepoId ? new Set([derivedActiveRepoId]) : new Set(),
  );
  React.useEffect(() => {
    if (derivedActiveRepoId) {
      setExpandedRepos((prev) => {
        if (prev.has(derivedActiveRepoId)) return prev;
        const next = new Set(prev);
        next.add(derivedActiveRepoId);
        return next;
      });
    }
  }, [derivedActiveRepoId]);
  const [collapsed, setCollapsed] = React.useState<boolean | null>(null);
  React.useEffect(() => {
    try {
      setCollapsed(window.localStorage.getItem("repowise:sidebar:collapsed") === "true");
    } catch {
      setCollapsed(false);
    }
  }, []);
  React.useEffect(() => {
    if (collapsed === null) return;
    try {
      window.localStorage.setItem("repowise:sidebar:collapsed", String(collapsed));
    } catch {
      // A blocked or full storage area should not make the sidebar unusable.
    }
  }, [collapsed]);
  // Read here, not only in the Setup row: its page decides which row is marked.
  const setup = useSetupEntry(repos, derivedActiveRepoId);

  // Workspace group: collapsed unless the user is on a workspace route, so
  // the (more used) per-repo navigation leads. Tracks route changes in both
  // directions; manual toggles win while the route type is unchanged.
  const isWorkspaceRoute = pathname?.startsWith("/workspace") ?? false;
  const [workspaceNavOpen, setWorkspaceNavOpen] = React.useState(isWorkspaceRoute);
  const wasWorkspaceRoute = React.useRef(isWorkspaceRoute);
  React.useEffect(() => {
    if (isWorkspaceRoute === wasWorkspaceRoute.current) return;
    wasWorkspaceRoute.current = isWorkspaceRoute;
    setWorkspaceNavOpen(isWorkspaceRoute);
  }, [isWorkspaceRoute]);

  const toggleRepo = (id: string) => {
    setExpandedRepos((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const isIconOnly = collapsed === true;

  return (
    <aside
      className={cn(
        "hidden md:flex print:hidden h-full flex-col border-r border-[var(--color-border-default)] bg-[var(--color-bg-surface)] shrink-0 motion-safe:transition-all motion-safe:duration-200",
        isIconOnly ? "w-[56px]" : "w-[280px]",
      )}
    >
      {/* Logo. Collapsed (56px) can't fit logo + toggle on one row — the
          button used to spill out over the breadcrumb — so stack them. */}
      <div
        className={cn(
          "flex items-center gap-3",
          // Derived from content rather than asserted. `h-14` was the only
          // fixed height in the sidebar, spent on static branding, and it set
          // the 56px-vs-36px proportion against the nav rows below.
          isIconOnly ? "flex-col gap-1.5 px-0 pt-3 pb-1" : "px-4 py-2.5",
        )}
      >
        <BrandLogo size={28} />
        {!isIconOnly && (
          <span className="text-base font-semibold text-[var(--color-text-primary)] tracking-tight flex-1 truncate">
            repowise
          </span>
        )}
        <button
          onClick={() => setCollapsed((c) => !c)}
          className={cn(
            "shrink-0 rounded-md p-2.5 text-[var(--color-text-tertiary)] hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-secondary)] transition-colors",
            !isIconOnly && "ml-auto",
          )}
          aria-label={isIconOnly ? ts("expandSidebar") : ts("collapseSidebar")}
          aria-expanded={!isIconOnly}
          aria-controls="sidebar-nav"
        >
          <PanelLeft
            className={cn(
              "h-4 w-4 motion-safe:transition-transform",
              isIconOnly && "rotate-180",
            )}
          />
        </button>
      </div>

      <ScrollArea className="flex-1" id="sidebar-nav">
        <div className={cn("px-3 py-2", isIconOnly && "px-2")}>
          {/* Global nav, at the size of a repo's own rows: these are
              shortcuts, not headings over the repositories below. */}
          <nav className="space-y-0.5">
            {GLOBAL_NAV.map((item) => (
              <SidebarNavItem
                key={item.href}
                item={item}
                isActive={isSidebarItemActive(item, pathname, setup.href)}
                size="sm"
                iconOnly={isIconOnly}
              />
            ))}
            <SidebarSetupItem setup={setup} pathname={pathname} iconOnly={isIconOnly} />
            <SidebarSearchButton iconOnly={isIconOnly} />
          </nav>

          {/* Workspace nav — only shown in workspace mode. Collapsed by
              default: per-repo navigation is the primary surface, so the
              cross-repo views tuck behind a toggle unless one is active. */}
          {isWorkspace && (
            <>
              {isIconOnly && <Separator className="my-4" />}
              {!isIconOnly && (
                <button
                  onClick={() => setWorkspaceNavOpen((v) => !v)}
                  aria-expanded={workspaceNavOpen}
                  aria-controls="sidebar-workspace-nav"
                  className="mb-1 mt-4 flex w-full items-center gap-1.5 rounded-md px-2 py-1 text-[10px] font-medium uppercase tracking-wider text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-secondary)]"
                >
                  <span className="flex-1 truncate text-left">{ts("workspace")}</span>
                  {workspaceNavOpen ? (
                    <ChevronDown className="h-3.5 w-3.5 shrink-0 opacity-60" />
                  ) : (
                    <ChevronRight className="h-3.5 w-3.5 shrink-0 opacity-60" />
                  )}
                </button>
              )}
              {(isIconOnly || workspaceNavOpen) && (
                // Workspace is a disclosure, exactly like a repository, so its
                // items are CHILDREN and get the child treatment: the same
                // indent, rule, and `sm` size a repo's own nav items get.
                // They were rendering at level-1 size, which made System Map
                // and Conformance look heavier than the repositories they
                // sit under.
                <nav
                  className={cn(
                    "space-y-0.5",
                    !isIconOnly &&
                      "ml-3.5 mt-0.5 border-l border-[var(--color-border-default)] pl-3",
                  )}
                  id="sidebar-workspace-nav"
                >
                  {(isIconOnly && !isWorkspaceRoute
                    ? WORKSPACE_NAV.slice(0, 1)
                    : WORKSPACE_NAV
                  ).map((item) => (
                    <SidebarNavItem
                      key={item.href}
                      item={item}
                      isActive={item.exact ? pathname === item.href : pathname.startsWith(`${item.href}`)}
                      size={isIconOnly ? "default" : "sm"}
                      iconOnly={isIconOnly}
                    />
                  ))}
                </nav>
              )}
            </>
          )}

          {repos.length > 0 && (
            <>
              {!isIconOnly && (
                <>
                  {/* A label or a rule, not both: the separator plus the
                      heading plus the brand block above them stacked ~150px
                      of chrome in front of the first repo row. */}
                  <p className="mb-1 mt-4 px-2 text-[10px] font-medium uppercase tracking-wider text-[var(--color-text-tertiary)]">
                    {ts("repositories")}
                  </p>
                </>
              )}
              {isIconOnly && <Separator className="my-4" />}
              <div className="space-y-0.5">
                {repos.map((repo) => {
                  const isExpanded = expandedRepos.has(repo.id);
                  const isActive = derivedActiveRepoId === repo.id;
                  const navGroups = repoNavGroups(repo.id);
                  // The server flags never-indexed repos (workspace members
                  // and plain registrations alike) with "needs_index";
                  // synthetic workspace entries additionally have "ws:" ids.
                  const isSynthetic = repo.id.startsWith("ws:");
                  const needsIndex =
                    repo.workspace_status === "needs_index" || isSynthetic;
                  const isMissing = repo.workspace_status === "missing_dir";

                  if (needsIndex || isMissing) {
                    // Unindexed entry: a status pill that routes to where
                    // the Index CTA lives, the Workspace dashboard for
                    // synthetic entries and the repo overview otherwise.
                    const indexHref = isSynthetic || isMissing
                      ? "/workspace"
                      : `/repos/${repo.id}/overview`;
                    if (isIconOnly) {
                      return (
                        <Tooltip key={repo.id}>
                          <TooltipTrigger asChild>
                            <Link
                              href={indexHref}
                              className="flex w-full items-center justify-center rounded-md p-2 text-[var(--color-text-tertiary)] opacity-60 transition-colors hover:bg-[var(--color-bg-elevated)]"
                              aria-label={`${repo.name} (${isMissing ? ts("statusDirectoryMissing") : ts("statusNeedsIndexing")})`}
                            >
                              <Circle className="h-2.5 w-2.5 stroke-current" />
                            </Link>
                          </TooltipTrigger>
                          <TooltipContent side="right">
                            {repo.workspace_alias ?? repo.name}
                            {" — "}
                            {isMissing ? ts("statusDirectoryMissing") : ts("statusNeedsIndexing")}
                          </TooltipContent>
                        </Tooltip>
                      );
                    }
                    return (
                      <Link
                        key={repo.id}
                        href={indexHref}
                        className={cn(ROW, ROW_L1, "text-[var(--color-text-tertiary)] hover:bg-[var(--color-bg-elevated)]")}
                        title={`${repo.workspace_alias ?? repo.name}\n${
                          isMissing
                            ? ts("titleDirectoryMissing")
                            : isSynthetic
                              ? ts("titleNotIndexedSynthetic")
                              : ts("titleNotIndexedRepo")
                        }`}
                      >
                        <RowGlyph>
                          <Circle className="h-2 w-2 stroke-current" />
                        </RowGlyph>
                        <MiddleTruncate
                          text={repo.workspace_alias ?? repo.name}
                          className="flex-1 text-left"
                        />
                        <span className="shrink-0 rounded-full bg-[var(--color-bg-elevated)] px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide text-[var(--color-text-tertiary)]">
                          {isMissing ? ts("pillMissing") : ts("pillIndex")}
                        </span>
                      </Link>
                    );
                  }

                  if (isIconOnly) {
                    // Collapsed: the active repo still exposes its full nav as
                    // icons (so the repository-view options stay reachable); inactive repos
                    // stay a single dot that jumps to their overview.
                    if (isActive) {
                      return (
                        <div key={repo.id} className="space-y-0.5">
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <div
                                className="flex w-full items-center justify-center rounded-md bg-[var(--color-bg-selected)] p-2 text-[var(--color-text-primary)]"
                                aria-label={repo.name}
                              >
                                <Circle className="h-2.5 w-2.5 fill-[var(--color-text-primary)]" />
                              </div>
                            </TooltipTrigger>
                            <TooltipContent side="right">{repo.name}</TooltipContent>
                          </Tooltip>
                          {navGroups.map((group, gi) => (
                            <React.Fragment key={group.id}>
                              {gi > 0 && <Separator className="my-1.5" />}
                              {group.items.map((item) => (
                                <SidebarNavItem
                                  key={item.href}
                                  item={item}
                                  isActive={isSidebarItemActive(item, pathname, setup.href)}
                                  iconOnly
                                />
                              ))}
                            </React.Fragment>
                          ))}
                        </div>
                      );
                    }
                    return (
                      <Tooltip key={repo.id}>
                        <TooltipTrigger asChild>
                          <Link
                            href={`/repos/${repo.id}/overview`}
                            className="flex w-full items-center justify-center rounded-md p-2 text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-secondary)]"
                            aria-label={repo.name}
                          >
                            <Circle className="h-2.5 w-2.5 fill-current" />
                          </Link>
                        </TooltipTrigger>
                        <TooltipContent side="right">{repo.name}</TooltipContent>
                      </Tooltip>
                    );
                  }

                  return (
                    <div key={repo.id}>
                      <button
                        onClick={() => toggleRepo(repo.id)}
                        aria-expanded={isExpanded}
                        aria-controls={`sidebar-repo-${repo.id}`}
                        // A long name is cut in the middle so the suffix that
                        // tells similar repos apart stays visible; the title
                        // carries the whole name.
                        title={repo.name}
                        className={cn(ROW, ROW_L1, isActive ? NAV_ROW_ACTIVE : NAV_ROW_IDLE)}
                      >
                        <RowGlyph>
                          <Circle
                            className={cn(
                              "h-2 w-2",
                              isActive
                                ? "fill-[var(--color-text-primary)] text-[var(--color-text-primary)]"
                                : "fill-[var(--color-text-tertiary)] text-[var(--color-text-tertiary)]",
                            )}
                          />
                        </RowGlyph>
                        <MiddleTruncate text={repo.name} className="flex-1 text-left" />
                        {/* Narrower than the leading slot on purpose: this is
                            a disclosure affordance, not a peer of the icon
                            column, and every px here is a px off the name. */}
                        {isExpanded ? (
                          <ChevronDown className="h-3.5 w-3.5 shrink-0 opacity-40" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5 shrink-0 opacity-40" />
                        )}
                      </button>
                      {isExpanded && (
                        <div id={`sidebar-repo-${repo.id}`} className="ml-3.5 mt-0.5 space-y-0.5 border-l border-[var(--color-border-default)] pl-3">
                          <NavGroupList
                            groups={navGroups}
                            pathname={pathname}
                            idPrefix={`sidebar-repo-${repo.id}`}
                            renderItem={(item) => (
                              <SidebarNavItem
                                item={item}
                                isActive={isSidebarItemActive(item, pathname, setup.href)}
                                size="sm"
                              />
                            )}
                          />
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>

              {!isIconOnly && (
                <div className="mt-2 px-0.5">
                  <AddRepoDialog variant="sidebar" />
                </div>
              )}
            </>
          )}

          {repos.length === 0 && !isIconOnly && (
            <>
              <Separator className="my-4" />
              {reposUnavailable ? (
                // Say what happened. Offering "add your first repo" to
                // someone whose server is unreachable is both wrong and
                // unactionable.
                <div className="space-y-1 px-2">
                  <p className="text-xs font-medium text-[var(--color-text-primary)]">
                    {ts("cantReachApiTitle")}
                  </p>
                  <p className="text-xs text-[var(--color-text-secondary)]">
                    {ts("cantReachApiBody")}
                  </p>
                </div>
              ) : (
                // First run: no repos to list, so the add action carries the
                // sidebar.
                <div className="px-0.5">
                  <AddRepoDialog />
                </div>
              )}
            </>
          )}
        </div>
      </ScrollArea>

      {/* Footer. Collapsed, it keeps the theme control rather than vanishing:
          at 56px the whole footer used to disappear, so theme, feedback, and
          version were unreachable without expanding first. */}
      {isIconOnly ? (
        <div className="flex flex-col items-center gap-1 border-t border-[var(--color-border-default)] py-1.5">
          <LanguageSwitcher compact />
          <ThemeToggle
            switchToDarkLabel={ts("switchToDarkTheme")}
            switchToLightLabel={ts("switchToLightTheme")}
          />
        </div>
      ) : (
        <div className="flex flex-col gap-2 border-t border-[var(--color-border-default)] px-3 py-2">
          <FeedbackButton />
          {/* Version, language and theme share a row. The toggle was a
              full-width bordered track stacked on its own line, which made a
              once-per-session control the tallest thing in the footer. */}
          <div className="flex items-center justify-between gap-2">
            <VersionFooter />
            <div className="flex items-center gap-1">
              <LanguageSwitcher />
              <ThemeToggle
                switchToDarkLabel={ts("switchToDarkTheme")}
                switchToLightLabel={ts("switchToLightTheme")}
              />
            </div>
          </div>
        </div>
      )}
    </aside>
  );
}

function SidebarSearchButton({ iconOnly }: { iconOnly: boolean }) {
  const ts = useTranslations("shell");
  const openPalette = () =>
    window.dispatchEvent(new CustomEvent("repowise:open-command-palette"));

  if (iconOnly) {
    return (
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            onClick={openPalette}
            aria-label={ts("openSearch")}
            className="flex w-full items-center justify-center rounded-lg p-2.5 text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)]"
          >
            <Search className="h-[18px] w-[18px] shrink-0" />
          </button>
        </TooltipTrigger>
        <TooltipContent side="right">{ts("openSearch")}</TooltipContent>
      </Tooltip>
    );
  }

  return (
    <button onClick={openPalette} className={cn(ROW, ROW_L2, NAV_ROW_IDLE)}>
      <RowGlyph>
        <Search className="h-3.5 w-3.5" />
      </RowGlyph>
      <span className="flex-1 truncate text-left">{ts("openSearch")}</span>
      <kbd className="rounded border border-[var(--color-border-default)] bg-[var(--color-bg-elevated)] px-1.5 py-0.5 text-[10px] text-[var(--color-text-tertiary)]">
        ⌘K
      </kbd>
    </button>
  );
}

/**
 * One row shape for the whole sidebar, so every label starts at the same x.
 * Dashboard, Settings, Setup and Search share the `sm` size of a repo's own
 * rows; a repository name is one step up, as the heading of its rows. The leading slot is a FIXED 18px box whatever it
 * holds — an 18px icon or an 8px status dot — because otherwise the repo
 * labels sat 10px left of the global-nav labels and the column read ragged.
 */
const ROW = "flex w-full items-center gap-2 rounded-lg px-2 transition-colors";
const ROW_L1 = "py-1.5 text-sm";
const ROW_L2 = "py-1.5 text-xs";

/** The fixed-width leading slot that keeps every label on the same column. */
function RowGlyph({ children }: { children: React.ReactNode }) {
  return (
    <span className="flex h-4 w-4 shrink-0 items-center justify-center">
      {children}
    </span>
  );
}

/**
 * The Setup row: always there, so setup can be reopened once it is done.
 * Links to the active repo's Setup page, or the workspace one with no
 * indexed repo active, and carries that repo's progress.
 */
function SidebarSetupItem({
  setup: { href, progress },
  pathname,
  iconOnly,
}: {
  setup: ReturnType<typeof useSetupEntry>;
  pathname: string;
  iconOnly: boolean;
}) {
  const text = useSetupProgressText(progress);
  return (
    <SidebarNavItem
      item={{ label: "Setup", labelKey: "setup", href, icon: ListChecks }}
      isActive={pathname === href}
      size="sm"
      iconOnly={iconOnly}
      trailing={<SetupProgressMark progress={progress} />}
      badge={<SetupRingBadge progress={progress} />}
      description={text}
    />
  );
}

function SidebarNavItem({
  item,
  isActive,
  size = "default",
  iconOnly = false,
  trailing,
  badge,
  description,
}: {
  item: NavItem;
  isActive: boolean;
  size?: "default" | "sm";
  iconOnly?: boolean;
  /** After the label in the expanded row. */
  trailing?: React.ReactNode;
  /** Over the icon in the collapsed row. */
  badge?: React.ReactNode;
  /** Appended to the collapsed row's name and tooltip. */
  description?: string;
}) {
  const t = useTranslations("nav");
  const label = t(item.labelKey);
  const Icon = item.icon;
  const newMark = useNavNewMark(item.href, label, item.exact);
  const { isNew } = newMark;
  const ariaLabel = description ? `${newMark.ariaLabel}, ${description}` : newMark.ariaLabel;

  if (iconOnly) {
    return (
      <Tooltip>
        <TooltipTrigger asChild>
          <Link
            href={item.href}
            aria-label={ariaLabel}
            className={cn(
              "relative flex items-center justify-center rounded-lg p-2.5 transition-colors",
              isActive ? NAV_ROW_ACTIVE : NAV_ROW_IDLE,
            )}
          >
            <Icon className="h-[18px] w-[18px] shrink-0" />
            {badge}
            {isNew && <NewMark dotOnly />}
          </Link>
        </TooltipTrigger>
        <TooltipContent side="right">{description ? `${label}, ${description}` : label}</TooltipContent>
      </Tooltip>
    );
  }

  return (
    <Link
      href={item.href}
      title={label}
      className={cn(ROW, size === "sm" ? ROW_L2 : ROW_L1, isActive ? NAV_ROW_ACTIVE : NAV_ROW_IDLE)}
    >
      <RowGlyph>
        <Icon className={size === "sm" ? "h-3.5 w-3.5" : "h-4 w-4"} />
      </RowGlyph>
      <span className="truncate">{label}</span>
      {isNew && <NewMark />}
      {trailing}
    </Link>
  );
}

