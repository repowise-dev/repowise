import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { getOverviewSummary } from "@/lib/api/overview";
import { getRepo } from "@/lib/api/repos";
import { overviewAskSuggestions } from "@/lib/overview-ask";
import { ChatInterface } from "@/components/chat/chat-interface";

interface Props {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ q?: string; conversation?: string }>;
}

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const { id } = await params;
  try {
    const repo = await getRepo(id);
    return { title: `${repo.name} · Chat` };
  } catch {
    return { title: "Repository" };
  }
}

/** Thin shell: the breadcrumb already names the repo, so the chat owns the page. */
export default async function RepoChatPage({ params, searchParams }: Props) {
  const { id } = await params;
  const { q, conversation } = await searchParams;

  // Only an empty chat shows starters; without the summary it keeps the general ones.
  const [repo, summary] = await Promise.all([
    getRepo(id).catch(() => null),
    q || conversation ? null : getOverviewSummary(id).catch(() => null),
  ]);
  if (!repo) notFound();
  const starters = summary
    ? overviewAskSuggestions(summary, await getTranslations("overview"), repo.name).map((s) => s.prompt)
    : [];

  return (
    <div className="flex h-full flex-col">
      <ChatInterface
        repoId={id}
        repoName={repo.name}
        starters={starters}
        {...(q ? { initialQuestion: q } : {})}
      />
    </div>
  );
}
