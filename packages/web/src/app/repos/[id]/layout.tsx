import { notFound } from "next/navigation";
import { ApiClientError } from "@/lib/api/client";
import { getRepo } from "@/lib/api/repos";
import { ActiveJobBannerWrapper as ActiveJobBanner } from "@/components/dashboard/active-job-banner-wrapper";
import { PageTransition } from "@/components/layout/page-transition";
import { ReindexHintBanner } from "@/components/layout/reindex-hint-banner";
import { RepoBreadcrumb } from "@/components/layout/repo-breadcrumb";
import { RepositoryChatProvider } from "@/components/chat/repository-chat-provider";
import { RepositoryChatDock } from "@/components/chat/repository-chat-dock";

interface RepoLayoutProps {
  children: React.ReactNode;
  params: Promise<{ id: string }>;
}

export default async function RepoLayout({ children, params }: RepoLayoutProps) {
  const { id } = await params;
  let repoName = id;
  let docsMode: "none" | "deterministic" | "llm" | null = null;
  try {
    const repo = await getRepo(id);
    repoName = repo.name;
    docsMode = repo.docs_mode ?? null;
  } catch (err) {
    // A repository the API does not know is gone; anything else is a failed
    // read, which keeps this URL and offers Retry (`app/repos/error.tsx`)
    // rather than dropping the person on the dashboard.
    if (err instanceof ApiClientError && err.status === 404) notFound();
    throw err;
  }
  return (
    <RepositoryChatProvider repoId={id} repoName={repoName}>
      {/* App chrome stays on screen: a printed page (the repo report) is the page alone. */}
      <div className="contents print:hidden">
        <ReindexHintBanner repoId={id} />
        <ActiveJobBanner repoId={id} />
        <RepoBreadcrumb repoName={repoName} docsMode={docsMode ?? "none"} />
      </div>
      <PageTransition>{children}</PageTransition>
      <div className="contents print:hidden">
        <RepositoryChatDock />
      </div>
    </RepositoryChatProvider>
  );
}
