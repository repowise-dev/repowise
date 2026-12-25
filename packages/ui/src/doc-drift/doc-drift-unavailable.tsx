import { FileQuestion } from "lucide-react";
import type { DocDriftUnavailable } from "@repowise-dev/types/doc-drift";

import { EmptyState } from "../shared/empty-state";
import type { DocDriftLabels } from "./doc-drift-labels";

/**
 * The three refusals, rendered here rather than pre-gated by each host.
 *
 * This is the state that matters most on this surface and the one most easily
 * lost. A drift pass that never ran produces an empty findings list, which is
 * indistinguishable from a repository whose documentation is correct — so the
 * engine returns a cause instead of an empty list, and a host that gates on
 * the cause itself grows its own wording for it. Health did exactly that and
 * hosted ended up with a forked "unscored" component.
 *
 * Each cause names something a reader can act on. "Reindex" in particular is
 * wrong advice for a locked database, which is why `drift_read_failed` is a
 * separate cause and not folded into the stale-index one.
 */
type Copy = { title: string; description: string; retryable: boolean };
export type DocDriftUnavailableCopy = Copy;

const COPY: Record<DocDriftUnavailable, Copy> = {
  not_computed: {
    title: "Documentation has not been checked yet",
    description:
      "This index holds no results for this check, so there is no telling whether the documents are correct. It runs as part of an update.",
    retryable: false,
  },
  index_predates_doc_drift: {
    title: "This index is older than the documentation check",
    description:
      "There is nothing to read yet. Re-index the repository to run it.",
    retryable: false,
  },
  drift_read_failed: {
    title: "Could not read the results",
    description:
      "The index is there but the read failed, usually because another process has the database locked. Re-indexing will not help; try again in a moment.",
    retryable: true,
  },
};

/**
 * For a cause this build does not know. The engine owns the vocabulary and can
 * grow it, and a hard lookup would take the whole tab down with an
 * `undefined.title` rather than degrade. Retryable, because an unrecognised
 * cause is not evidence that retrying is pointless.
 */
const UNKNOWN: Copy = {
  title: "Documentation drift is unavailable",
  description:
    "The index gave a reason this version does not recognise. Updating Repowise may explain it.",
  retryable: true,
};

/** The copy for one refusal, for a surface too small for the full state. */
export function docDriftUnavailableCopy(
  reason: DocDriftUnavailable,
): DocDriftUnavailableCopy {
  return COPY[reason] ?? UNKNOWN;
}

export function DocDriftUnavailableState({
  reason,
  titleAs,
  onRetry,
  labels,
}: {
  reason: DocDriftUnavailable;
  titleAs?: "h2" | "h3";
  /** Offered only where retrying could change the answer. */
  onRetry?: (() => void) | undefined;
  labels?: Pick<DocDriftLabels, "unavailable" | "retry"> | undefined;
}) {
  // Whether to retry stays the shared copy's call; a host only translates it.
  const copy = {
    ...docDriftUnavailableCopy(reason),
    ...labels?.unavailable[reason in COPY ? reason : "unknown"],
  };
  return (
    <EmptyState
      bare
      icon={<FileQuestion className="h-6 w-6" />}
      title={copy.title}
      description={copy.description}
      {...(titleAs ? { titleAs } : {})}
      {...(copy.retryable && onRetry
        ? { action: { label: labels?.retry ?? "Retry", onClick: onRetry } }
        : {})}
    />
  );
}
