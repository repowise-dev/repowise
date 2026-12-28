"use client";

import * as React from "react";
import {
  DECISION_KIND_LABELS,
  decisionAcceptanceBlockers,
  decisionSourceLabel,
  type DecisionRecord,
} from "@repowise-dev/types/decisions";
import { DocsMoreMenu } from "../docs/docs-more-menu";
import { formatDate, parseDateOrNull, stripMarkdown } from "../lib/format";
import { Button } from "../ui/button";
import { AdaptivePanel } from "../shared/adaptive-panel";
import { SlashBreaks } from "../shared/file-path";
import { DetailSection, SHEET_HEADING_CLASS, SheetHeading } from "../shared/sheet-parts";
import { describeRecordStaleness } from "./decision-staleness";
import { VerificationBadge } from "./verification-badge";
import {
  GapList,
  ReasonField,
  isReasonGap,
  type DecisionAcceptOptions,
} from "./decision-confirm";
import { DecisionAppliedLine, DecisionOrigin } from "./decision-origin";
import {
  CopyPromptVerb,
  PUT_IN_FORCE_LABEL,
  RECORD_PROMPT_MENU_LABEL,
  inForceManualItems,
  promptMenuItems,
  recordPromptKinds,
  type RecordPromptCopy,
} from "./decision-record-verbs";
import { ACTION_LINK } from "../shared/link-styles";

/**
 * One record of the review queue, read in full without leaving the queue.
 *
 * The table keeps a row to one or two lines so the queue can be scanned; this
 * holds what the row cut: the whole decision and its reason, the quote it was
 * drawn from, every path it names with the hotspots marked, and why the
 * contract would refuse it. The verbs are repeated here so a reviewer can read
 * and decide in one place, and acting moves the drawer to the next record.
 *
 * Presentation only, like the rest of this directory: the host writes.
 */
export interface DecisionReviewDrawerProps {
  decision: DecisionRecord | null;
  /** Whether the review verbs apply: only a candidate is accepted or dismissed. */
  reviewable: boolean;
  onClose: () => void;
  /** Accepts; `options.reason` carries a reason typed in the drawer. */
  onAccept?: ((decision: DecisionRecord, options?: DecisionAcceptOptions) => void) | undefined;
  onDismiss?: ((decision: DecisionRecord) => void) | undefined;
  /** Re-accepts a decision whose files moved. Given only where it applies. */
  onReaffirm?: ((decision: DecisionRecord) => void) | undefined;
  /** Pins or unpins a decision in force. Given only where it applies. */
  onPin?: ((decision: DecisionRecord, pinned: boolean) => void) | undefined;
  /**
   * Copies the record's agent prompts: the first one is the drawer's main
   * button, the rest sit under More.
   */
  copies?: RecordPromptCopy | undefined;
  /** The host's own prompt buttons, for a host that gives no `copies`. */
  prompts?: React.ReactNode;
  readOnlyReason?: string | undefined;
  pending?: boolean | undefined;
  /** The full record page, where its fields are edited. */
  href: string;
  Link: React.ElementType<{
    href: string;
    className?: string;
    children: React.ReactNode;
  }>;
  /** Slot for marks the caller already renders on the row (currency, signer). */
  marks?: React.ReactNode;
}

/** Quote provenance as quiet row meta, matching the queue table. */
const EVIDENCE_META = "text-2xs text-[var(--color-text-tertiary)]";

export function DecisionReviewDrawer({
  decision: d,
  reviewable,
  onClose,
  onAccept,
  onDismiss,
  onReaffirm,
  onPin,
  copies,
  prompts,
  readOnlyReason,
  pending,
  href,
  Link,
  marks,
}: DecisionReviewDrawerProps) {
  return (
    <AdaptivePanel
      open={d !== null}
      onOpenChange={(o) => (!o ? onClose() : undefined)}
      title={d ? <SheetHeading name={stripMarkdown(d.title)} /> : null}
      titleClassName={SHEET_HEADING_CLASS}
      eyebrow={d ? recordedLine(d) : undefined}
      closeLabel="Close"
    >
      {d && (
        <DrawerBody
          // Keyed so a reason typed for one record never carries to the next.
          key={d.id}
          d={d}
          reviewable={reviewable}
          onAccept={onAccept}
          onDismiss={onDismiss}
          onReaffirm={onReaffirm}
          onPin={onPin}
          copies={copies}
          prompts={prompts}
          readOnlyReason={readOnlyReason}
          pending={pending}
          href={href}
          Link={Link}
          marks={marks}
        />
      )}
    </AdaptivePanel>
  );
}

/** Where the record came from and when it was recorded. */
function recordedLine(d: DecisionRecord): string {
  const source = decisionSourceLabel(d.source);
  return parseDateOrNull(d.created_at) ? `${source} · recorded ${formatDate(d.created_at)}` : source;
}

type BodyProps = Omit<DecisionReviewDrawerProps, "decision" | "onClose"> & {
  d: DecisionRecord;
};

function DrawerBody(props: BodyProps) {
  const { d, reviewable, onAccept } = props;
  const blockers = decisionAcceptanceBlockers(d);
  const reason = stripMarkdown(d.rationale || d.context || "");
  const [typed, setTyped] = React.useState("");
  const needsReason = blockers.some(isReasonGap);
  const otherGaps = blockers.filter((b) => !isReasonGap(b));
  const askReason = reviewable && !!onAccept && needsReason && otherGaps.length === 0;
  return (
    <>
      <DrawerActions {...props} blockers={blockers} typedReason={askReason ? typed : ""} />
      <div className="space-y-6 px-4 pb-6 pt-5 text-sm">
        <DetailSection title="Decision">
          <p className="text-[var(--color-text-primary)]">{stripMarkdown(d.decision || d.title)}</p>
        </DetailSection>
        {reason && (
          <DetailSection title="Why">
            <p className="text-[var(--color-text-secondary)]">{reason}</p>
          </DetailSection>
        )}
        <DecisionOrigin decision={d} />
        <DecisionAppliedLine decision={d} />
        {askReason && (
          <ReasonField
            id={`drawer-reason-${d.id}`}
            value={typed}
            onChange={setTyped}
            disabled={props.pending}
          />
        )}
        <EvidenceField d={d} />
        <ScopeField d={d} />
        {reviewable && onAccept && otherGaps.length > 0 && (
          <GapList gaps={otherGaps} id={d.id} onRecordPage={false} />
        )}
      </div>
    </>
  );
}

/** The record's marks and its verbs, above everything it says. */
function DrawerActions({
  d,
  marks,
  href,
  Link,
  ...verbs
}: BodyProps & { blockers: string[]; typedReason: string }) {
  const flagged = d.verification && d.verification !== "exact" ? d.verification : null;
  return (
    <div className="sticky top-0 z-10 space-y-3 border-b border-[var(--color-border-default)] bg-[var(--color-bg-root)] px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 empty:hidden">
        {marks}
        {flagged && <VerificationBadge verification={flagged} />}
      </div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <DrawerVerbs d={d} {...verbs} />
        <Link href={href} className={`text-xs ${ACTION_LINK}`}>
          Open and edit the full record
        </Link>
      </div>
    </div>
  );
}

type VerbProps = Pick<
  BodyProps,
  | "d"
  | "reviewable"
  | "onAccept"
  | "onDismiss"
  | "onReaffirm"
  | "onPin"
  | "copies"
  | "prompts"
  | "readOnlyReason"
  | "pending"
> & { blockers: string[]; typedReason: string };

/** Copy prompt first, then a candidate's review verbs, then everything else under More. */
function DrawerVerbs(props: VerbProps) {
  const { d, reviewable, onReaffirm, onPin, copies, prompts, readOnlyReason, pending } = props;
  const [primary, ...others] = copies ? recordPromptKinds(d) : [];
  const manual = readOnlyReason ? [] : inForceManualItems(d, { onPin, onReaffirm }, pending ?? false);
  return (
    <>
      {copies && primary && (
        <CopyPromptVerb
          copied={copies.copied === d.id}
          onCopy={() => copies.copy(d, primary)}
          title={RECORD_PROMPT_MENU_LABEL[primary]}
        />
      )}
      {prompts}
      {readOnlyReason ? (
        <span className="text-xs text-[var(--color-text-tertiary)]">{readOnlyReason}</span>
      ) : (
        reviewable && <ReviewVerbs {...props} />
      )}
      <DocsMoreMenu
        groups={[
          {
            key: "agent",
            label: "Hand to your agent",
            items: copies ? promptMenuItems(others, (kind) => copies.copy(d, kind)) : [],
          },
          { key: "manual", label: "Do it yourself", items: manual },
        ]}
      />
      <span role="status" aria-live="polite" className="text-xs text-[var(--color-text-secondary)] empty:sr-only">
        {copies?.note}
      </span>
    </>
  );
}

function ReviewVerbs({ d, onAccept, onDismiss, pending, blockers, typedReason }: VerbProps) {
  // A reason typed below fills the one gap a reader can fill here.
  const reason = typedReason.trim();
  const open = blockers.filter((b) => !(reason && isReasonGap(b)));
  return (
    <div className="flex items-center gap-2">
      {onAccept && (
        <Button
          variant="outline"
          size="sm"
          disabled={pending || open.length > 0}
          onClick={() => (reason ? onAccept(d, { reason }) : onAccept(d))}
        >
          {pending ? "Putting in force…" : PUT_IN_FORCE_LABEL}
        </Button>
      )}
      {onDismiss && (
        <Button variant="ghost" size="sm" disabled={pending} onClick={() => onDismiss(d)}>
          Dismiss
        </Button>
      )}
    </div>
  );
}

function EvidenceField({ d }: { d: DecisionRecord }) {
  const evidence = d.evidence_preview;
  if (!evidence?.source_quote) return null;
  const more = (d.evidence_count ?? 0) - 1;
  const where = evidence.evidence_file
    ? ` · ${evidence.evidence_file}${evidence.evidence_line != null ? `:${evidence.evidence_line}` : ""}`
    : "";
  return (
    <DetailSection title="Evidence">
      <figure className="space-y-1 border-l border-[var(--color-border-default)] pl-3">
        <blockquote className="whitespace-pre-wrap text-xs italic text-[var(--color-text-secondary)]">
          &ldquo;{stripMarkdown(evidence.source_quote)}&rdquo;
        </blockquote>
        <figcaption className={EVIDENCE_META}>
          {decisionSourceLabel(evidence.source)}
          {where}
          {more > 0 ? ` · ${more} more` : ""}
        </figcaption>
      </figure>
    </DetailSection>
  );
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

function ScopeField({ d }: { d: DecisionRecord }) {
  const hot = new Set(d.hotspot_files ?? []);
  const scope = [...d.affected_files, ...d.affected_modules];
  const staleness = describeRecordStaleness(d);
  const label =
    scope.length === 0
      ? "Scope"
      : `Scope · ${plural(scope.length, "path", "paths")}${hot.size ? ` · ${plural(hot.size, "hotspot", "hotspots")}` : ""}`;
  return (
    <DetailSection title={label}>
      {scope.length === 0 ? (
        <p className="text-[var(--color-text-secondary)]">
          {d.kind === "agreement"
            ? `${DECISION_KIND_LABELS.agreement}: governs the whole repository.`
            : "Names no file or module."}
        </p>
      ) : (
        <ul className="space-y-0.5">
          {scope.map((p) => (
            <li key={p} className="flex items-baseline gap-2 font-mono text-xs">
              <span className="min-w-0 text-[var(--color-text-secondary)] [overflow-wrap:break-word]">
                <SlashBreaks text={p} />
              </span>
              {hot.has(p) && <span className="shrink-0 text-[var(--color-text-tertiary)]">hotspot</span>}
            </li>
          ))}
        </ul>
      )}
      {staleness.kind === "moved" && (
        <p className="mt-1.5 text-xs text-[var(--color-text-tertiary)]">{staleness.sentence}</p>
      )}
    </DetailSection>
  );
}
