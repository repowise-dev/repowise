"use client";

/** The services view of the Knowledge Graph: the system page over one repository's run view. */

import { useCallback, useMemo, type ReactNode } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { ScanSearch } from "lucide-react";
import type { RunView } from "@repowise-dev/types/workspace";
import { PageShell } from "@repowise-dev/ui/shared/page-shell";
import { SystemPage, parseSystemPage, writeSystemPage, type SystemPageState } from "@repowise-dev/ui/workspace/system-map";
import { useSystemPageCopy } from "@/app/workspace/system-map/use-system-page-copy";
import { useUrlParams } from "@/lib/hooks/use-url-params";
import { useIsWorkspaceMember } from "@/lib/hooks/use-workspace";

export function ServicesView({ repoId, run, switcher }: { repoId: string; run: RunView; switcher: ReactNode }) {
  const t = useTranslations("views.knowledgeGraph");
  const map = useTranslations("systemMap");
  const words = useSystemPageCopy();
  const copy = useMemo(
    () => ({
      ...words,
      calledByNone: t("noCallerHere"),
      kind: (kind: string) => (kind === "outside" ? t("outsideHere") : words.kind(kind)),
    }),
    [words, t],
  );
  const member = useIsWorkspaceMember(repoId);
  const { searchParams, editParams } = useUrlParams(`/repos/${repoId}/knowledge-graph`);
  const state = useMemo(() => parseSystemPage((key) => searchParams.get(key)), [searchParams]);
  const onStateChange = useCallback(
    (next: SystemPageState, navigates: boolean) => editParams((p) => writeSystemPage(p, next), navigates ? "push" : "replace"),
    [editParams],
  );
  const { running, connections } = run.services_first;
  return (
    <PageShell
      title={t("title")}
      icon={<ScanSearch />}
      description={map("deployedUnits", { units: running, connections })}
      actions={switcher}
      maxWidth="wide"
    >
      {/* Always the same words, so that they do not tell what a reader may not see. */}
      {member && (
        <p className="mb-4 text-xs text-[var(--color-text-secondary)]">
          {t.rich("oneRepo", {
            link: (words) => (
              <Link href="/workspace/system-map" className="text-[var(--color-accent-primary)] hover:underline">
                {words}
              </Link>
            ),
          })}
        </p>
      )}
      <SystemPage runView={run} state={state} onStateChange={onStateChange} copy={copy} />
    </PageShell>
  );
}
