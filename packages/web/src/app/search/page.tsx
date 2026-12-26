import type { Metadata } from "next";
import { Suspense } from "react";
import { getTranslations } from "next-intl/server";
import { TextSearch } from "lucide-react";
import { PageShell } from "@repowise-dev/ui/shared/page-shell";
import { listRepos } from "@/lib/api/repos";
import type { RepoResponse } from "@/lib/api/types";
import { CodeSearchView } from "@/components/search/code-search-view";

export async function generateMetadata(): Promise<Metadata> {
  const t = await getTranslations("codeSearch");
  return { title: t("title") };
}

/**
 * Code search across every indexed repository: a word, an identifier, a
 * regular expression or a file name, answered from the checked-out files
 * (`GET /api/code-search`) rather than from the generated wiki.
 *
 * The server hands over the repository list for the scope picker; the query,
 * its options and the results live in one client leaf that keeps them in the
 * URL, so a search is a shareable address.
 */
export default async function CodeSearchPage() {
  const t = await getTranslations("codeSearch");
  let repos: RepoResponse[] = [];
  try {
    repos = await listRepos();
  } catch {
    repos = [];
  }
  const searchable = repos
    // Unindexed workspace entries carry a synthetic `ws:` id and are not searched.
    .filter((r) => !r.id.startsWith("ws:") && r.local_path && !r.workspace_status?.match(/needs_index|missing_dir/))
    .map((r) => ({ id: r.id, name: r.name }))
    .sort((a, b) => a.name.localeCompare(b.name));

  return (
    <PageShell title={t("title")} description={t("description")} icon={<TextSearch />}>
      <Suspense>
        <CodeSearchView repos={searchable} />
      </Suspense>
    </PageShell>
  );
}
