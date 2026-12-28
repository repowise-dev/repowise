import type { DocDriftFinding } from "@repowise-dev/types/doc-drift";

import { cn } from "../lib/cn";
import { SlashBreaks } from "../shared/file-path";
import { describeFinding, type DocDriftLabels } from "./doc-drift-labels";

/** A path, heading or symbol inside a sentence: whole, wrapping after a slash first. */
export function DriftName({ children, small = false }: { children: string; small?: boolean }) {
  return (
    <span
      className={cn(
        "font-mono text-[var(--color-text-primary)] [overflow-wrap:anywhere]",
        // Beside 12px copy the usual step down would be too small to read.
        !small && "text-[0.85em]",
      )}
    >
      <SlashBreaks text={children} />
    </span>
  );
}

/** "Line 125 links to X, which is not in the repository", without the line. */
export function FindingSentence({
  finding,
  labels,
}: {
  finding: DocDriftFinding;
  labels: DocDriftLabels;
}) {
  const { sentence, name, document } = describeFinding(finding);
  return (
    <>
      {labels.sentence(sentence, {
        name: <DriftName>{name}</DriftName>,
        document: <DriftName>{document}</DriftName>,
      })}
    </>
  );
}
