"use client";

import type { AffectedSignal, BlastRadiusResponse, ChangeReview } from "@repowise-dev/types/blast-radius";
import { CollapsibleSection } from "../shared/collapsible-section";
import { CochangeTable } from "./cochange-table";
import { ChangeSize } from "./change-review";
import { PathRef } from "./blast-radius-verdict";
import { missingPartners, missingPartnersTotal } from "./blast-prompt-input";
import type { Reach } from "./blast-map-model";
import { formatNumber } from "../lib/format";

type Result = BlastRadiusResponse & { affected_signals?: AffectedSignal[]; missing_partners_total?: number | null };

/**
 * The details a review rarely needs first, collapsed and last: changed files
 * with no test, the files history says usually change with these that this
 * change leaves out, and the change's size. Each section stays out when it
 * has nothing in it.
 */
function UntestedList({ paths, fileHref }: { paths: string[]; fileHref: ((path: string) => string) | undefined }) {
  return (
    <ul className="space-y-1.5">
      {paths.map((path) => (
        <li key={path} className="flex min-w-0 items-center justify-between gap-x-3 gap-y-0.5 text-xs max-sm:flex-wrap">
          <PathRef path={path} href={fileHref?.(path)} />
        </li>
      ))}
    </ul>
  );
}

export function ReviewDetails({
  result,
  reach,
  fileHref,
  review,
}: {
  result: Result;
  reach: Reach;
  fileHref: ((path: string) => string) | undefined;
  /** The change's score and tests; its size shows here when there is one. */
  review?: ChangeReview | null | undefined;
}) {
  // One meaning per number: changed files with no test. Tests and files the
  // index does not have yet are not in it.
  const changed = reach.changed.filter((m) => m.untested).map((m) => m.path);
  const partners = missingPartnersTotal(result);
  const listed = missingPartners(result).length;
  if (changed.length === 0 && partners === 0 && !review) return null;
  return (
    <div>
      {changed.length > 0 && (
        <CollapsibleSection title="Changed files with no test" hint={formatNumber(changed.length)}>
          <UntestedList paths={changed} fileHref={fileHref} />
        </CollapsibleSection>
      )}
      {partners > 0 && (
        <CollapsibleSection
          title="Usually change together, not in this change"
          hint={`${formatNumber(partners)} ${partners === 1 ? "file" : "files"}`}
        >
          <CochangeTable rows={result.cochange_warnings} />
          {listed < partners && (
            <p className="mt-2 text-xs text-[var(--color-text-tertiary)]">
              The strongest pairs, naming {formatNumber(listed)} of the {formatNumber(partners)} files.
            </p>
          )}
        </CollapsibleSection>
      )}
      {review && <ChangeSize risk={review.risk} />}
    </div>
  );
}
