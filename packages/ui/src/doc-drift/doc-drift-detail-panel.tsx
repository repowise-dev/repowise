"use client";

/**
 * One finding in full: the line as the document wrote it, where it sits, what
 * the check looked for, and the likely new name when there is one.
 */

import type { DocDriftFinding } from "@repowise-dev/types/doc-drift";

import { cn } from "../lib/cn";
import { AdaptivePanel } from "../shared/adaptive-panel";
import { FilePath } from "../shared/file-path";
import {
  DEFAULT_DOC_DRIFT_LABELS,
  describeFinding,
  findingNotes,
  type DescribedFinding,
  type DocDriftLabels,
} from "./doc-drift-labels";
import { DriftName, FindingSentence } from "./finding-sentence";
import { FixWithAi } from "./fix-with-ai";
import { QUIET_LINK, RouterAnchor } from "./router-anchor";

/** The evidence line carrying the enclosing heading trail. */
const TRAIL_PREFIX = "under: ";
/** The resolver's verdict slug; the panel says it in words instead. */
const VERDICT_PREFIX = "resolution: ";
/** The engine keeps this much of a line; one that long was cut. */
const CONTEXT_CAP = 300;
const DEFINED_IN = /^defined in (.+) at ([0-9a-f]{7,40})$/;

export interface DocDriftDetailPanelProps {
  finding: DocDriftFinding | null;
  onOpenChange: (open: boolean) => void;
  /** Link to the document itself. */
  documentHref: (path: string, line?: number) => string;
  /** Hand this one finding to an agent. */
  onPrompt: (finding: DocDriftFinding) => void;
  /** Client-side routing for the document link, when the host has a router. */
  navigate?: ((href: string) => void) | undefined;
  /** What a finding does and does not claim. */
  basis: string;
  labels?: Partial<DocDriftLabels> | undefined;
}

export function DocDriftDetailPanel({
  finding,
  onOpenChange,
  documentHref,
  onPrompt,
  navigate,
  basis,
  labels,
}: DocDriftDetailPanelProps) {
  if (!finding) {
    // AdaptivePanel needs a title even while closed; rendering nothing until
    // there is a finding keeps the closed state from inventing one.
    return null;
  }

  const l = { ...DEFAULT_DOC_DRIFT_LABELS, ...labels };
  const described = describeFinding(finding);
  const notes = findingNotes(finding, l);
  const trail = finding.evidence.find((line) => line.startsWith(TRAIL_PREFIX));

  return (
    <AdaptivePanel
      open
      onOpenChange={onOpenChange}
      title={<FilePath path={finding.file_path} line={finding.line_number} mode="full" />}
      titleClassName="min-w-0 text-[var(--color-text-primary)]"
      widthClassName="md:max-w-[620px]"
    >
      {/* The floating Ask button covers the foot of a phone sheet, hence the padding. */}
      <div className="flex flex-col gap-6 px-4 pt-5 pb-24 md:pb-5 text-[15px] leading-relaxed text-[var(--color-text-secondary)]">
        <div className="flex flex-col gap-3">
          <p>
            <span className="text-[var(--color-text-primary)]">{l.line(finding.line_number)}</span>{" "}
            <FindingSentence finding={finding} labels={l} />
            {notes.length > 0 ? (
              <span className="text-xs text-[var(--color-text-tertiary)]"> ({notes.join(", ")})</span>
            ) : null}
          </p>
          <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
            <RouterAnchor
              href={documentHref(finding.file_path, finding.line_number)}
              navigate={navigate}
              className={cn("text-xs font-medium", QUIET_LINK)}
            >
              {l.openDocument}
            </RouterAnchor>
            <FixWithAi label={l.fixOne} onClick={() => onPrompt(finding)} />
          </div>
        </div>

        {/* Evidence, not a verdict: the reader still confirms it. */}
        {described.suggestion && (
          <Section title={l.likelyNow}>
            <p>
              <DriftName>{described.suggestion}</DriftName>
            </p>
            {finding.suggestion_basis && (
              <p className="text-xs text-[var(--color-text-tertiary)]">
                {l.suggestionBasis[finding.suggestion_basis] ?? finding.suggestion_basis}
              </p>
            )}
          </Section>
        )}

        {finding.context && (
          <Section title={l.asWritten}>
            <blockquote className="border-l border-[var(--color-border-hover)] pl-3 font-mono text-xs leading-relaxed whitespace-pre-wrap text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
              {finding.context}
              {finding.context.length >= CONTEXT_CAP ? "…" : null}
            </blockquote>
          </Section>
        )}

        {trail && (
          <Section title={l.where}>
            <p>{trail.slice(TRAIL_PREFIX.length)}</p>
          </Section>
        )}

        <Checked finding={finding} described={described} labels={l} />

        {/* Here, not in a footnote: someone is about to edit a file on the
            strength of the finding. */}
        <p className="border-t border-[var(--color-border-default)] pt-4 text-xs leading-relaxed text-[var(--color-text-tertiary)] [text-wrap:pretty]">
          {basis}
        </p>
      </div>
    </AdaptivePanel>
  );
}

/**
 * The resolver's trace in words. Its first line restates the reference and its
 * verdict is a slug, so both give way to the sentence; anything this build does
 * not recognise is printed as the engine wrote it.
 */
function Checked({
  finding,
  described,
  labels: l,
}: {
  finding: DocDriftFinding;
  described: DescribedFinding;
  labels: DocDriftLabels;
}) {
  const restated = `${finding.file_path}:${finding.line_number} states `;
  const known = described.sentence !== "other";
  const lines = finding.evidence.filter(
    (line) =>
      !line.startsWith(TRAIL_PREFIX) &&
      !line.startsWith(restated) &&
      !(known && line.startsWith(VERDICT_PREFIX)),
  );
  if (!known && lines.length === 0) return null;

  return (
    <Section title={l.checked}>
      {described.sentence !== "other" && <p>{l.looked[described.sentence]}</p>}
      {lines.map((line) => {
        const defined = DEFINED_IN.exec(line);
        return (
          <p key={line}>
            {defined ? (
              l.definedIn(<DriftName>{defined[1]!}</DriftName>, <DriftName>{defined[2]!}</DriftName>)
            ) : (
              <DriftName>{line}</DriftName>
            )}
          </p>
        );
      })}
    </Section>
  );
}

function Section({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <section className="flex flex-col gap-1">
      <h3 className="text-xs text-[var(--color-text-tertiary)]">{title}</h3>
      {children}
    </section>
  );
}
