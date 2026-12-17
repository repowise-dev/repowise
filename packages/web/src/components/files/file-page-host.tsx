"use client";

import type { ReactNode } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { FilePage, type FilePageTab, type FileTabDef } from "@repowise-dev/ui/files";

interface FilePageHostProps {
  repositoryMarkdown: boolean;
  header: ReactNode;
  tabs: FileTabDef[];
  panels: Partial<Record<FilePageTab, ReactNode>>;
  initialTab?: FilePageTab | undefined;
  /**
   * Tabs whose body the current server render could not produce, so clicking
   * one has to go back for it.
   */
  refetchTabs?: FilePageTab[];
}

/** Client host for the file entity page: keeps the active tab in the URL for
 *  deep links without re-running the aggregate for the tabs that do not need
 *  it. Everything it renders arrived as server markup. */
export function FilePageHost({
  repositoryMarkdown,
  header,
  tabs,
  panels,
  initialTab,
  refetchTabs = [],
}: FilePageHostProps) {
  const router = useRouter();
  const pathname = usePathname();
  // Reading `window.location.search` gave the URL the browser happened to be
  // showing rather than the one React rendered, and it is the pattern
  // packages/ui/README.md rules out for the shared components this hosts.
  const searchParams = useSearchParams();

  const onTabChange = (tab: FilePageTab) => {
    const sp = new URLSearchParams(searchParams.toString());
    // A bare Markdown URL can reopen Documentation on reload.
    if (tab === "overview" && !repositoryMarkdown) sp.delete("tab");
    else sp.set("tab", tab);
    const qs = sp.toString();
    const query = qs ? "?" + qs : "";

    // A slim response or deferred Markdown may need a server round trip.
    // Other panels are already available, so just update the URL.
    if (refetchTabs.includes(tab)) {
      // An immediate switch during hydration can leave the empty panel
      // mounted despite a successful RSC response. Only repository Markdown
      // needs this navigation. A query-only URL keeps the dashboard prefix.
      if (tab === "doc" && repositoryMarkdown) window.location.replace(query);
      else router.replace(pathname + query, { scroll: false });
      return;
    }
    // Native history needs the browser path, including any dashboard prefix.
    window.history.replaceState(null, "", window.location.pathname + query);
  };

  return (
    <FilePage
      header={header}
      tabs={tabs}
      panels={panels}
      initialTab={initialTab}
      onTabChange={onTabChange}
    />
  );
}
