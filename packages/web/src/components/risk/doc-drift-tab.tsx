"use client";

/**
 * Doc drift host — binds the shared {@link DocDriftView} to web's `/api`
 * client, `/repos/:id` routing and the message catalog. The composition (lede,
 * filter, findings, and every refusal state) lives in
 * `@repowise-dev/ui/doc-drift`, so web and hosted render the same view.
 */

import { useMemo } from "react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { DocDriftView, type DocDriftAdapter, type DocDriftLabels } from "@repowise-dev/ui/doc-drift";
import { fileEntityPath } from "@repowise-dev/ui/shared/entity";
import { getDocDrift, getDocDriftReferences } from "@/lib/api/doc-drift";

/** Web's adapter, shared by the drift tab and the file page's references list. */
export function useDocDriftAdapter(repoId: string): DocDriftAdapter {
  const router = useRouter();
  return useMemo(() => {
    const prefix = `/repos/${repoId}`;
    return {
      cacheKey: repoId,
      listFindings: (opts) => getDocDrift(repoId, opts),
      listReferences: (target) => getDocDriftReferences(repoId, target),
      // The line is dropped rather than appended: no file view renders `#L<n>`
      // anchors yet, and a fragment that resolves nowhere teaches the reader
      // that the link goes somewhere it does not.
      documentHref: (path) => fileEntityPath(prefix, path),
      navigate: (href) => router.push(href),
    };
  }, [repoId, router]);
}

export function DocDriftTab({
  repoId,
  initialDocument,
}: {
  repoId: string;
  /** From `?document=` on the Docs drift page. */
  initialDocument?: string | undefined;
}) {
  const adapter = useDocDriftAdapter(repoId);
  const t = useTranslations("views.docDrift");
  const labels = useDocDriftLabels();
  return (
    <DocDriftView
      labels={labels}
      clean={{ title: t("cleanTitle"), description: t("cleanBody") }}
      // Remount on a new deep link: the view reads it once, as initial state.
      key={initialDocument ?? ""}
      adapter={adapter}
      initialDocument={initialDocument}
    />
  );
}

const KINDS = ["path", "link", "anchor", "command", "symbol"] as const;
const LOOKED = ["path", "link", "heading", "headingElsewhere", "makeTarget", "script", "symbol"] as const;
const BASES = ["package_split", "git_rename", "similar_heading", "similar_target", "symbol_rename"] as const;
const CAUSES = ["not_computed", "index_predates_doc_drift", "drift_read_failed", "unknown"] as const;

/** One catalog string per key, as the record the shared view reads. */
function pick<K extends string, V>(keys: readonly K[], read: (key: K) => V): Record<K, V> {
  return Object.fromEntries(keys.map((key) => [key, read(key)])) as Record<K, V>;
}

/** The view's copy from the catalog; exported for its test. */
export function useDocDriftLabels(): DocDriftLabels {
  const t = useTranslations("views.docDrift");
  return useMemo<DocDriftLabels>(
    () => ({
      summary: (findings, documents) => t("summary", { findings, documents }),
      coverage: t("coverage"),
      caution: t("caution"),
      newSinceUpdate: (count) => t("newSinceUpdate", { count }),
      showing: (shown, total) => t("showing", { shown, total }),
      kindFilter: t("kindFilter"),
      allKinds: t("allKinds"),
      kinds: pick(KINDS, (key) => t(`kinds.${key}`)),
      sentence: (sentence, { name, document }) =>
        t.rich(`sentence.${sentence}`, { name: () => name, document: () => document }),
      line: (line) => t("line", { line: String(line) }),
      isNew: t("isNew"),
      mayBeExample: t("mayBeExample"),
      lessCertain: t("lessCertain"),
      likelyNow: t("likelyNow"),
      fixAll: t("fixAll"),
      fixOne: t("fixOne"),
      fixOneNamed: (document, line) => t("fixOneNamed", { document, line: String(line) }),
      onlyDocument: (document) => t.rich("onlyDocument", { document: () => document }),
      showAll: t("showAll"),
      nothingHere: t("nothingHere"),
      loadError: t("loadError"),
      refreshError: t("refreshError"),
      staleRows: t("staleRows"),
      retry: t("retry"),
      asWritten: t("asWritten"),
      where: t("where"),
      checked: t("checked"),
      looked: pick(LOOKED, (key) => t(`looked.${key}`)),
      definedIn: (place, commit) =>
        t.rich("definedIn", { place: () => place, commit: () => commit }),
      suggestionBasis: pick(BASES, (key) => t(`suggestionBasis.${key}`)),
      openDocument: t("openDocument"),
      promptTitle: t("promptTitle"),
      promptDescription: t("promptDescription"),
      unavailable: pick(CAUSES, (key) => ({
        title: t(`unavailable.${key}.title`),
        description: t(`unavailable.${key}.description`),
      })),
    }),
    [t],
  );
}
