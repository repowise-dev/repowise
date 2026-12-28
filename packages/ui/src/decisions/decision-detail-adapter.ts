import type { ElementType, ReactNode } from "react";
import type {
  DecisionEvidence,
  DecisionRecord,
  DecisionLineageEntry,
  DecisionStatusUpdate,
} from "@repowise-dev/types/decisions";
import type { DecisionRecordPromptKind } from "./decision-record-verbs";

/** Link element the host injects (e.g. `next/link`); defaults to `<a>`. */
export type DecisionLinkComponent = ElementType<{
  href: string;
  className?: string;
  "aria-label"?: string;
  children: ReactNode;
}>;

/**
 * App-injected data + navigation + slots for the shared {@link DecisionDetail}.
 *
 * The view owns the composition — the markdown body, evolution lineage, the
 * writable module-link editor, the evidence drawer, the AI verification prompt,
 * and the confirm/undo status actions. The host supplies *how* to fetch/mutate,
 * *where* links go, and an optional linked-issues panel (e.g. Jira), so web and
 * hosted render the same view from one source.
 */
export interface DecisionDetailAdapter {
  /** Seeds the view's SWR cache keys — keep it stable per repo + decision. */
  cacheKey: string;
  repoId: string;
  /** Prefix for the evolution lineage links; defaults to `/repos/{repoId}`. */
  linkPrefix?: string;

  /** Supersession/evolution chain, ordered root -> current. */
  getLineage(): Promise<DecisionLineageEntry[]>;
  /** Evidence rows backing the decision — fetched lazily when the drawer opens. */
  getEvidence(): Promise<DecisionEvidence[]>;
  /** Sibling ids in list order, for prev/next navigation. */
  listSiblingIds(): Promise<string[]>;
  /** Module-path suggestions for the linkage editor autocomplete. */
  listModuleSuggestions(): Promise<string[]>;
  /** Persist a status and/or linkage change. */
  patchDecision(patch: DecisionStatusUpdate): Promise<void>;
  /**
   * Reverses the reader's own latest accept or dismiss, returning the
   * decision to where it was before, and resolves to the decision as it now
   * stands (refetched when the write does not return it). Given, every Undo
   * on the page calls it; without it, undoing an accept asks to dismiss.
   * A refusal (say, the latest review was someone else's) rejects with the
   * server's sentence, which the page shows as is.
   */
  undoReview?(): Promise<Pick<DecisionRecord, "status">>;

  /** href to the decisions list. */
  decisionsHref(): string;
  /** href to a sibling decision. */
  decisionHref(decisionId: string): string;
  /** href to the commits view, optionally filtered to a commit or sort. */
  commitsHref(opts?: { commit?: string; sort?: string }): string;
  /** href to the hotspots/churn view for the affected areas. */
  hotspotsHref(): string;
  /**
   * href for a file reference (an evidence row's file and line). Optional: a
   * host without a file view leaves the location as text.
   */
  fileHref?(path: string, line?: number | null): string;

  /** Link element for internal navigation. Defaults to `<a>`. */
  LinkComponent?: DecisionLinkComponent;
  /** Optional linked-issues panel (e.g. Jira). Host supplies or omits. */
  renderLinkedIssues?(): ReactNode;
  /**
   * The prompt that hands this one candidate to the reader's agent to check
   * and then accept or dismiss. A candidate's "Copy prompt" copies it when
   * there is no `loadRecordPrompt`, in place of the generic verification prompt.
   */
  reviewPrompt?(decision: DecisionRecord): string;
  /**
   * Pins or unpins this decision, as a person. Given, a decision in force
   * offers Pin or Unpin.
   */
  setPinned?(pinned: boolean): Promise<void>;
  /**
   * Reads one of this record's agent prompts from the server (check it, change
   * it, veto it, pin or unpin it). Given, the page's Copy prompt button copies
   * the record's first prompt and the others sit under More.
   */
  loadRecordPrompt?(kind: DecisionRecordPromptKind): Promise<string | null | undefined>;
}
