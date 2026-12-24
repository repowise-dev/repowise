"use client";

import { useCallback, useMemo } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { Waypoints } from "lucide-react";
import {
  SystemPage,
  buildSystemView,
  parseSystemPage,
  writeSystemPage,
  type ContractRef,
  type LoadImpact,
  type SystemMapRouteLoader,
  type SystemPageState,
} from "@repowise-dev/ui/workspace/system-map";
import { ApiError } from "@repowise-dev/ui/shared/api-error";
import { CommandLine } from "@repowise-dev/ui/shared/command-line";
import { EmptyState } from "@repowise-dev/ui/shared/empty-state";
import { PageShell } from "@repowise-dev/ui/shared/page-shell";
import { Skeleton } from "@repowise-dev/ui/ui/skeleton";
import { getWorkspaceBlastRadius, getWorkspaceContracts } from "@/lib/api/workspace";
import {
  useWorkspaceArchitecture,
  useWorkspaceDiagnostics,
  useWorkspaceGraph,
  useWorkspaceSystemGraph,
} from "@/lib/hooks/use-workspace";
import { useUrlParams } from "@/lib/hooks/use-url-params";
import { useServiceLinks } from "./use-service-links";
import { useSystemPageCopy } from "./use-system-page-copy";

/**
 * Route search: the contract links matching every term. Only the links are
 * read, so one contract row is enough. Ceiling: the endpoint sends every
 * matching link; a short query on a very large estate wants a link limit there.
 */
const loadRoutes: SystemMapRouteLoader = async (q) => (await getWorkspaceContracts({ q, limit: 1 })).links;

/** What depends on a part. History edges are left out: changing together is not depending. */
const loadImpact: LoadImpact = (part) => getWorkspaceBlastRadius({ target: part, includeBehavioral: false });

function contractHref(ref: ContractRef): string {
  const params = new URLSearchParams({ contract: ref.contract_id, repo: ref.repo });
  if (ref.file_path) params.set("file", ref.file_path);
  return `/workspace/contracts?${params.toString()}`;
}

export default function SystemMapPage() {
  const t = useTranslations("systemMap");
  const copy = useSystemPageCopy();
  const { searchParams, editParams } = useUrlParams("/workspace/system-map");

  const { data: graph, isLoading, error } = useWorkspaceSystemGraph("map");
  // A server without the lean view sends the diagnostics inside the graph.
  const { data: diagnostics } = useWorkspaceDiagnostics(Boolean(graph && !graph.diagnostics));
  const { data: architecture } = useWorkspaceArchitecture();
  const { data: repoGraph } = useWorkspaceGraph();
  const loadLinksBetween = useServiceLinks();

  const state = useMemo(() => parseSystemPage((key) => searchParams.get(key)), [searchParams]);
  const onStateChange = useCallback(
    (next: SystemPageState, navigates: boolean) => editParams((p) => writeSystemPage(p, next), navigates ? "push" : "replace"),
    [editParams],
  );
  const repoHref = useMemo(() => {
    const ids = new Map(repoGraph?.nodes.map((n) => [n.name, n.repo_id]));
    return (repo: string) => (ids.has(repo) ? `/repos/${ids.get(repo)}/overview` : null);
  }, [repoGraph]);
  const counts = useMemo(() => {
    if (!graph?.nodes.length) return null;
    const repos = new Set(graph.nodes.map((n) => n.repo)).size;
    // A repository nothing was found in has no part, and is named under the map.
    const all = Math.max(repoGraph?.nodes.length ?? 0, repos);
    const estate = t(all > repos ? "estateOf" : "estate", { parts: graph.nodes.length, repos, all });
    return t("count", { estate, links: buildSystemView(graph).links.length });
  }, [graph, repoGraph, t]);

  return (
    <PageShell title={t("title")} icon={<Waypoints />} description={counts ?? t("description")} maxWidth="wide">
      {isLoading ? (
        <div className="flex flex-col gap-6" aria-hidden>
          <Skeleton className="h-10 w-[480px] max-w-full" />
          <Skeleton className="h-[420px] w-full rounded-lg" />
        </div>
      ) : error ? (
        <ApiError title={t("failed")} message={error instanceof Error ? error.message : undefined} />
      ) : !graph?.nodes.length ? (
        <EmptyState icon={<Waypoints />} title={t("empty")} description={t("emptyHint")}>
          <CommandLine command="repowise update --workspace" />
        </EmptyState>
      ) : (
        <SystemPage
          graph={graph}
          state={state}
          onStateChange={onStateChange}
          loadRoutes={loadRoutes}
          loadLinksBetween={loadLinksBetween}
          loadImpact={loadImpact}
          diagnostics={graph.diagnostics ?? diagnostics}
          evidence={architecture?.evidence}
          contractHref={contractHref}
          repoHref={repoHref}
          LinkComponent={Link}
          copy={copy}
        />
      )}
    </PageShell>
  );
}
