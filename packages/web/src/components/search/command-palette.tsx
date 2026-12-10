"use client";

import { useEffect, useState, useCallback, useMemo } from "react";
import { usePathname, useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { Command } from "cmdk";
import useSWR from "swr";
import { Search, LayoutDashboard, Settings, BookOpen, FileCode, Layers, Link2, GitMerge, MessageSquare, TextSearch } from "lucide-react";
import { useSearch } from "@/lib/hooks/use-search";
import { FilePath } from "@repowise-dev/ui/shared/file-path";
import { commandPaletteShortcutIsClaimed } from "@repowise-dev/ui/lib/command-palette-scope";
import { fileEntityPath } from "@repowise-dev/ui/shared/entity";
import { getFilesIndex } from "@/lib/api/files";
import { repoNavItems } from "@/components/layout/nav-items";
import { isDocumentSectionId, pageHref } from "@/lib/utils/page-href";
import type { RepoResponse, SearchResultResponse, WorkspaceResponse } from "@/lib/api/types";

interface CommandPaletteProps {
  repos: RepoResponse[];
  workspace?: WorkspaceResponse | null;
}

export function CommandPalette({ repos, workspace }: CommandPaletteProps) {
  const t = useTranslations("shell.commandPalette");
  const tn = useTranslations("nav");
  const isWorkspace = workspace?.is_workspace ?? false;
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const router = useRouter();
  const pathname = usePathname();

  const { results, isLoading } = useSearch(query, { limit: 8 });

  // Active repo: from the URL when inside one, else the only repo.
  const activeRepo = useMemo(() => {
    const m = pathname?.match(/^\/repos\/([^/]+)/);
    const fromPath = m ? repos.find((r) => r.id === m[1]) : undefined;
    return fromPath ?? (repos.length === 1 ? repos[0] : undefined);
  }, [pathname, repos]);

  // A hit opens in the repository holding it. One that names none opens in the
  // active repo, else the first.
  const hitRepoId = (r: SearchResultResponse) =>
    r.repository_id ?? activeRepo?.id ?? repos[0]?.id ?? "";
  const otherRepoName = (r: SearchResultResponse) => {
    const id = hitRepoId(r);
    return id === activeRepo?.id ? undefined : repos.find((repo) => repo.id === id)?.name;
  };

  const repoPages = useMemo(
    () => (activeRepo ? repoNavItems(activeRepo.id) : []),
    [activeRepo],
  );

  // File jump — fetched lazily (only once the palette is open with a repo in
  // scope) and cached; the Files page shares the same SWR key so this is warm
  // after a visit there. We do our own ranking and cap the rendered set so the
  // palette never mounts thousands of cmdk items.
  const { data: filesData } = useSWR(
    open && activeRepo ? `files-index:${activeRepo.id}` : null,
    () => getFilesIndex(activeRepo!.id),
    { revalidateOnFocus: false },
  );

  const fileMatches = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!activeRepo || q.length < 2 || !filesData) return [];
    const scored: { path: string; score: number }[] = [];
    for (const f of filesData.files) {
      const path = f.file_path.toLowerCase();
      const idx = path.indexOf(q);
      if (idx === -1) continue;
      const base = f.file_path.split("/").pop()?.toLowerCase() ?? "";
      // Rank: basename match beats mid-path; earlier match beats later.
      const score = (base.includes(q) ? 0 : 1000) + idx;
      scored.push({ path: f.file_path, score });
    }
    scored.sort((a, b) => a.score - b.score || a.path.length - b.path.length);
    return scored.slice(0, 12).map((s) => s.path);
  }, [query, activeRepo, filesData]);

  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        // A surface with its own palette owns the shortcut while it is
        // mounted. Without this both dialogs opened on one keypress, stacked.
        // The sidebar and mobile nav still reach this palette by event, so it
        // stays available where the scoped one cannot answer.
        if (commandPaletteShortcutIsClaimed()) return;
        e.preventDefault();
        setOpen((o) => !o);
      }
    };
    const openHandler = () => setOpen(true);
    window.addEventListener("keydown", handler);
    window.addEventListener("repowise:open-command-palette", openHandler);
    return () => {
      window.removeEventListener("keydown", handler);
      window.removeEventListener("repowise:open-command-palette", openHandler);
    };
  }, []);

  const navigate = useCallback(
    (href: string) => {
      router.push(href);
      setOpen(false);
      setQuery("");
    },
    [router],
  );

  return (
    <Command.Dialog
      open={open}
      onOpenChange={setOpen}
      label={t("label")}
      className="fixed inset-0 z-[calc(var(--z-modal)+1)] flex items-start justify-center pt-[10vh] sm:pt-[20vh] px-4"
    >
      <div
        className="fixed inset-0 bg-black/60 backdrop-blur-sm"
        onClick={() => setOpen(false)}
      />
      <div className="relative z-10 w-full max-w-xl rounded-xl border border-[var(--color-border-default)] bg-[var(--color-bg-overlay)] shadow-2xl overflow-hidden">
        <div className="flex items-center gap-3 px-4 py-3 border-b border-[var(--color-border-default)]">
          <Search className="h-4 w-4 text-[var(--color-text-tertiary)] shrink-0" />
          <Command.Input
            value={query}
            onValueChange={setQuery}
            placeholder={t("placeholder")}
            className="flex-1 bg-transparent text-sm text-[var(--color-text-primary)] outline-none placeholder:text-[var(--color-text-tertiary)]"
          />
          <kbd className="hidden sm:inline-flex items-center rounded border border-[var(--color-border-default)] px-1.5 py-0.5 text-xs text-[var(--color-text-tertiary)] font-mono">
            ESC
          </kbd>
        </div>

        <Command.List className="max-h-[60dvh] overflow-y-auto py-2">
          <Command.Empty className="px-4 py-8 text-center text-sm text-[var(--color-text-tertiary)]">
            {isLoading ? t("searching") : t("noResults")}
          </Command.Empty>

          {/* Quick-ask — always available when a repo is in scope */}
          {activeRepo && (
            <Command.Group heading={t("askGroup")} className="px-2 pb-1">
              <Command.Item
                value={`ask-repowise ${query}`}
                onSelect={() =>
                  navigate(
                    query.trim()
                      ? `/repos/${activeRepo.id}/chat?q=${encodeURIComponent(query.trim())}`
                      : `/repos/${activeRepo.id}/chat`,
                  )
                }
                className="flex items-center gap-2.5 rounded-md px-3 py-2 text-sm text-[var(--color-text-secondary)] cursor-pointer hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)] data-[selected=true]:bg-[var(--color-bg-elevated)] data-[selected=true]:text-[var(--color-text-primary)]"
              >
                <MessageSquare className="h-4 w-4 text-[var(--color-accent-primary)]" />
                <span className="truncate">
                  {query.trim() ? (
                    <>
                      {t("askWithQuery", { query: query.trim() })}
                    </>
                  ) : (
                    t("askEmpty")
                  )}
                </span>
              </Command.Item>
            </Command.Group>
          )}

          {/* Code search — grep across every indexed repository */}
          <CodeSearchGroup query={query} navigate={navigate} />

          {/* Per-repo page navigation */}
          {activeRepo && repoPages.length > 0 && (
            <Command.Group heading={t("goTo", { repo: activeRepo.name })} className="px-2 pb-1">
              {repoPages.map((item) => {
                const Icon = item.icon;
                return (
                  <Command.Item
                    key={item.href}
                    value={`goto ${activeRepo.name} ${item.label}`}
                    onSelect={() => navigate(item.href)}
                    className="flex items-center gap-2.5 rounded-md px-3 py-2 text-sm text-[var(--color-text-secondary)] cursor-pointer hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)] data-[selected=true]:bg-[var(--color-bg-elevated)] data-[selected=true]:text-[var(--color-text-primary)]"
                  >
                    <Icon className="h-4 w-4" />
                    {tn(item.labelKey)}
                  </Command.Item>
                );
              })}
            </Command.Group>
          )}

          {/* Quick navigation */}
          <Command.Group
            heading={t("navigate")}
            className="px-2 pb-1"
          >
            <Command.Item
              value="dashboard"
              onSelect={() => navigate("/")}
              className="flex items-center gap-2.5 rounded-md px-3 py-2 text-sm text-[var(--color-text-secondary)] cursor-pointer hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)] data-[selected=true]:bg-[var(--color-bg-elevated)] data-[selected=true]:text-[var(--color-text-primary)]"
            >
              <LayoutDashboard className="h-4 w-4" />
              {tn("dashboard")}
            </Command.Item>
            <Command.Item
              value="code search grep"
              onSelect={() => navigate("/search")}
              className="flex items-center gap-2.5 rounded-md px-3 py-2 text-sm text-[var(--color-text-secondary)] cursor-pointer hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)] data-[selected=true]:bg-[var(--color-bg-elevated)] data-[selected=true]:text-[var(--color-text-primary)]"
            >
              <TextSearch className="h-4 w-4" />
              {tn("codeSearch")}
            </Command.Item>
            <Command.Item
              value="settings"
              onSelect={() => navigate("/settings")}
              className="flex items-center gap-2.5 rounded-md px-3 py-2 text-sm text-[var(--color-text-secondary)] cursor-pointer hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)] data-[selected=true]:bg-[var(--color-bg-elevated)] data-[selected=true]:text-[var(--color-text-primary)]"
            >
              <Settings className="h-4 w-4" />
              {tn("settings")}
            </Command.Item>
          </Command.Group>

          {/* Workspace */}
          {isWorkspace && (
            <Command.Group heading={t("workspace")} className="px-2 pb-1">
              <Command.Item
                value="workspace-overview"
                onSelect={() => navigate("/workspace")}
                className="flex items-center gap-2.5 rounded-md px-3 py-2 text-sm text-[var(--color-text-secondary)] cursor-pointer hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)] data-[selected=true]:bg-[var(--color-bg-elevated)] data-[selected=true]:text-[var(--color-text-primary)]"
              >
                <Layers className="h-4 w-4" />
                {t("workspaceOverview")}
              </Command.Item>
              <Command.Item
                value="workspace-contracts"
                onSelect={() => navigate("/workspace/contracts")}
                className="flex items-center gap-2.5 rounded-md px-3 py-2 text-sm text-[var(--color-text-secondary)] cursor-pointer hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)] data-[selected=true]:bg-[var(--color-bg-elevated)] data-[selected=true]:text-[var(--color-text-primary)]"
              >
                <Link2 className="h-4 w-4" />
                {tn("contracts")}
              </Command.Item>
              <Command.Item
                value="workspace-co-changes"
                onSelect={() => navigate("/workspace/co-changes")}
                className="flex items-center gap-2.5 rounded-md px-3 py-2 text-sm text-[var(--color-text-secondary)] cursor-pointer hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)] data-[selected=true]:bg-[var(--color-bg-elevated)] data-[selected=true]:text-[var(--color-text-primary)]"
              >
                <GitMerge className="h-4 w-4" />
                {tn("coChanges")}
              </Command.Item>
            </Command.Group>
          )}

          {/* Repos */}
          {repos.length > 0 && (
            <Command.Group heading={t("repositories")} className="px-2 pb-1">
              {repos.map((repo) => (
                <Command.Item
                  key={repo.id}
                  value={`repo-${repo.name}`}
                  onSelect={() => navigate(`/repos/${repo.id}/overview`)}
                  className="flex items-center gap-2.5 rounded-md px-3 py-2 text-sm text-[var(--color-text-secondary)] cursor-pointer hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)] data-[selected=true]:bg-[var(--color-bg-elevated)] data-[selected=true]:text-[var(--color-text-primary)]"
                >
                  <BookOpen className="h-4 w-4" />
                  {repo.name}
                </Command.Item>
              ))}
            </Command.Group>
          )}

          {/* File jump */}
          {activeRepo && fileMatches.length > 0 && (
            <Command.Group heading={t("files")} className="px-2 pb-1">
              {fileMatches.map((path) => {
                return (
                  <Command.Item
                    // Embed the query so cmdk's own filter keeps our pre-ranked
                    // matches visible instead of re-filtering them out.
                    key={path}
                    value={`file ${path} ${query}`}
                    onSelect={() =>
                      navigate(fileEntityPath(`/repos/${activeRepo.id}`, path))
                    }
                    className="flex items-center gap-2.5 rounded-md px-3 py-2 text-sm cursor-pointer hover:bg-[var(--color-bg-elevated)] data-[selected=true]:bg-[var(--color-bg-elevated)]"
                  >
                    <FileCode className="h-4 w-4 shrink-0 text-[var(--color-text-tertiary)]" />
                    <FilePath path={path} fold className="text-[13px] text-[var(--color-text-primary)]" />
                  </Command.Item>
                );
              })}
            </Command.Group>
          )}

          {/* Search results */}
          {results.length > 0 && (
            <Command.Group heading={t("pages")} className="px-2 pb-1">
              {results.map((r) => (
                <Command.Item
                  key={`${hitRepoId(r)} ${r.page_id}`}
                  // The server already matched these, often on body text the
                  // title lacks. Leading with the query keeps cmdk's own filter
                  // from hiding them and scores every hit alike, so the
                  // server's order stands; repo and page id keep values unique.
                  value={`${query} page ${hitRepoId(r)} ${r.page_id}`}
                  // File pages and document sections open their file page,
                  // everything else opens inside the docs SPA.
                  onSelect={() => navigate(pageHref(hitRepoId(r), r.page_id))}
                  className="flex flex-col items-start rounded-md px-3 py-2 text-sm cursor-pointer hover:bg-[var(--color-bg-elevated)] data-[selected=true]:bg-[var(--color-bg-elevated)]"
                >
                  <span className="text-[var(--color-text-primary)] font-medium">
                    {r.title}
                    {otherRepoName(r) && (
                      <span className="ml-2 font-normal text-[var(--color-text-tertiary)]">
                        {otherRepoName(r)}
                      </span>
                    )}
                  </span>
                  {isDocumentSectionId(r.page_id) ? (
                    <span className="flex max-w-full items-center gap-2 text-[var(--color-text-tertiary)]">
                      <span className="shrink-0 font-mono text-[10px] uppercase tracking-[0.12em]">
                        {t("documentSection")}
                      </span>
                      <FilePath path={r.target_path} mode="middle-ellipsis" />
                    </span>
                  ) : (
                    <FilePath
                      path={r.target_path}
                      mode="middle-ellipsis"
                      className="text-[var(--color-text-tertiary)]"
                    />
                  )}
                </Command.Item>
              ))}
            </Command.Group>
          )}
        </Command.List>

        <div className="border-t border-[var(--color-border-default)] px-4 py-2 flex items-center gap-4 text-xs text-[var(--color-text-tertiary)]">
          <span>{t("hintNavigate")}</span>
          <span>{t("hintSelect")}</span>
          <span>{t("hintClose")}</span>
        </div>
      </div>
    </Command.Dialog>
  );
}

/** "Search the code for …": a jump to /search with the palette's query. */
function CodeSearchGroup({ query, navigate }: { query: string; navigate: (href: string) => void }) {
  const t = useTranslations("shell.commandPalette");
  const trimmed = query.trim();
  if (trimmed.length < 2) return null;
  return (
    <Command.Group heading={t("codeSearchGroup")} className="px-2 pb-1">
      <Command.Item
        value={`code-search ${query}`}
        onSelect={() => navigate(`/search?q=${encodeURIComponent(trimmed)}`)}
        className="flex items-center gap-2.5 rounded-md px-3 py-2 text-sm text-[var(--color-text-secondary)] cursor-pointer hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)] data-[selected=true]:bg-[var(--color-bg-elevated)] data-[selected=true]:text-[var(--color-text-primary)]"
      >
        <TextSearch className="h-4 w-4 text-[var(--color-accent-primary)]" />
        <span className="truncate">{t("codeSearchWithQuery", { query: trimmed })}</span>
      </Command.Item>
    </Command.Group>
  );
}
