"use client";

/**
 * CodeGraphTreeView — the Architecture tab that draws the dependency graph as
 * an outline instead of a canvas.
 *
 * Data comes from the same `/api/graph/{repo_id}` payload the Map tab's file
 * scope draws (`useGraph`), under the same SWR key, so moving between the two
 * tabs is a re-render rather than a second fetch, and a revalidation on one is
 * a revalidation on both. Nothing here resolves imports or builds a graph: the
 * server already ships each edge's `imported_names`.
 *
 * The node cap is real, so it is stated. `/api/graph` returns the most
 * connected slice of a large repo with `truncated=true`; an outline that showed
 * 1,500 of 3,194 files without saying so would read as the whole repository.
 * Same banner and same stepped "load more" as the canvas, for that reason.
 */

import { useCallback, useState } from "react";
import Link from "next/link";
import { CodeGraphTree } from "@repowise-dev/ui/graph/code-graph-tree";
import { GraphTruncationBanner, truncationFigures } from "@repowise-dev/ui/graph/graph-truncation-banner";
import {
  GraphScopeSwitcher,
  type GraphScope,
} from "@repowise-dev/ui/graph/graph-scope-controls";
import { fileEntityPath } from "@repowise-dev/ui/shared/entity";
import { PageShell } from "@repowise-dev/ui/shared/page-shell";
import { ApiError } from "@repowise-dev/ui/shared/api-error";
import { toFriendlyMessage } from "@repowise-dev/ui/lib/errors";
import { useGraph } from "@/lib/hooks/use-graph";
import { useGraphMapCopy } from "@/components/graph/use-graph-map-copy";

export function CodeGraphTreeView({
  repoId,
  scope,
  onScopeChange,
}: {
  repoId: string;
  /** Controlled by the page, which owns `?view=`, so the one scope control on
   *  this axis carries the way back to the canvas. */
  scope: GraphScope;
  onScopeChange: (scope: GraphScope) => void;
}) {
  const [graphLimit, setGraphLimit] = useState<number | undefined>(undefined);
  const { graph, error, isLoading, mutate } = useGraph(repoId, graphLimit);
  const mapCopy = useGraphMapCopy();

  const fileHref = useCallback(
    (path: string) => fileEntityPath(`/repos/${repoId}`, path),
    [repoId],
  );

  if (error && !graph) {
    return (
      <ApiError
        title="Couldn't load the code graph"
        message={toFriendlyMessage(error)}
        onRetry={() => void mutate()}
      />
    );
  }

  return (
    <PageShell
      maxWidth="wide"
      title="Code graph tree"
      description="The same files and dependencies the Map draws, as a tree you can open. Expand a directory to walk it, then a file to see the types it imports and which file each one comes from."
      actions={<GraphScopeSwitcher scope={scope} onScopeChange={onScopeChange} copy={mapCopy.scope} />}
    >
      {graph?.truncated && graph.total_node_count != null && (
        <GraphTruncationBanner
          {...truncationFigures(graph)}
          limit={graphLimit ?? graph.nodes.length}
          onLoadMore={(nextLimit) => setGraphLimit(nextLimit)}
          copy={mapCopy.truncation}
        />
      )}

      <CodeGraphTree
        graph={graph}
        isLoading={isLoading}
        fileHref={fileHref}
        LinkComponent={Link}
      />
    </PageShell>
  );
}
