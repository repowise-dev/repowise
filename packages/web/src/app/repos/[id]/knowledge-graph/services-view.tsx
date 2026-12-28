"use client";

/** The services view of the Knowledge Graph: the system page over one repository's run view. */

import { useCallback, useMemo, type ReactNode } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import type { RunView } from "@repowise-dev/types/workspace";
import { fileEntityPath } from "@repowise-dev/ui/shared/entity";
import { PageShell } from "@repowise-dev/ui/shared/page-shell";
import { SystemPage, buildView, countView, parseSystemPage, writeSystemPage, type SystemPageState } from "@repowise-dev/ui/workspace/system-map";
import { architecturePath } from "@/app/workspace/system-map/part-paths";
import { useSystemPageCopy } from "@/app/workspace/system-map/use-system-page-copy";
import { useUrlParams } from "@/lib/hooks/use-url-params";
import { useIsWorkspaceMember } from "@/lib/hooks/use-workspace";
import { VIEW_ICONS } from "@repowise-dev/ui/view-icons";

export function ServicesView({ repoId, run, switcher }: { repoId: string; run: RunView; switcher: ReactNode }) {
  const t = useTranslations("views.knowledgeGraph");
  const map = useTranslations("systemMap");
  const words = useSystemPageCopy();
  const copy = useMemo(
    () => ({
      ...words,
      calledByNone: t("noCallerHere"),
      bandOutside: (n: number) => t("outsideFound", { n }),
      kind: (kind: string) => (kind === "outside" || kind === "external" ? t("outsideHere") : words.kind(kind)),
    }),
    [words, t],
  );
  const member = useIsWorkspaceMember(repoId);
  const { searchParams, editParams } = useUrlParams(`/repos/${repoId}/knowledge-graph`);
  const state = useMemo(() => parseSystemPage((key) => searchParams.get(key)), [searchParams]);
  const onStateChange = useCallback(
    (next: SystemPageState, navigates: boolean) =>
      editParams((p) => {
        // The system page takes `view` for an old param of its own; here it names this view.
        const view = p.get("view");
        writeSystemPage(p, next);
        if (view) p.set("view", view);
      }, navigates ? "push" : "replace"),
    [editParams],
  );
  const { parts, connections } = useMemo(() => countView(buildView(undefined, run)), [run]);
  const base = `/repos/${repoId}`;
  const partHref = useCallback((_repo: string, path: string | null) => architecturePath(base, path), [base]);
  const fileHref = useCallback((_repo: string, path: string) => fileEntityPath(base, path), [base]);
  return (
    <PageShell
      title={t("title")}
      icon={<VIEW_ICONS.knowledgeGraph />}
      description={map("countOne", { parts, links: connections })}
      actions={switcher}
      maxWidth="wide"
    >
      {/* Always the same words, so that they do not tell what a reader may not see. */}
      {member && (
        <p className="mb-4 text-xs text-[var(--color-text-secondary)]">
          {t.rich("oneRepo", {
            link: (words) => (
              <Link href="/workspace/system-map" className="text-[var(--color-text-primary)] underline underline-offset-[3px]">
                {words}
              </Link>
            ),
          })}
        </p>
      )}
      <SystemPage runView={run} state={state} onStateChange={onStateChange} partHref={partHref} fileHref={fileHref} LinkComponent={Link} copy={copy} />
    </PageShell>
  );
}
