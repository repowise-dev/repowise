/**
 * Change Records: one merged change (PR, MR, Gerrit change or lone commit)
 * reconstructed from git, as the native versioned JSON record.
 *
 * Generated from the server's response models
 * (`packages/server/src/repowise/server/schemas/changes.py`), so the wire
 * shape cannot drift. `provenance` is null while AI attribution is off for
 * the repository; forge metadata fields are null when unknown, never empty.
 *
 * `ChangeListItem` is a list row: the record without its file and commit
 * lists, plus `evidence_summary` (kept checklist status counts) when the list
 * asked for it.
 *
 * `ChangeEvidence` is the record's evidence checklist (twin of
 * `repowise.core.changes.evidence`): one `EvidenceItem` per kind in
 * `EVIDENCE_KINDS`, each with a `status` and the `basis` it rests on. The
 * risk score is one item, never the headline.
 *
 * `ChangeBriefingResponse` is what changed in a window (`7d`, `30d`, or
 * `since` a reader's marker): the top-ranked components as themes, what might
 * break, the measured shape, every touched component in `ranked`, and the
 * repository model's prose once `prose_status` is `ready`.
 */
export type {
  BriefingBreakGroup,
  BriefingChange,
  BriefingCoverage,
  BriefingRanked,
  BriefingShape,
  BriefingStory,
  BriefingTheme,
  BriefingWindow,
  ChangeAuthor,
  ChangeBriefingResponse,
  ChangeEvidence,
  ChangeEvidenceSummary,
  ChangeFile,
  ChangeForgeMetadata,
  ChangeIdentity,
  ChangeListItem,
  ChangeListResponse,
  ChangeNarrative,
  ChangeProvenance,
  ChangeRecord,
  EvidenceItem,
} from "./generated/http.js";

/** Bumped when an evidence field is renamed or removed or changes meaning. */
export const EVIDENCE_SCHEMA_VERSION = 1;

/** Every item a checklist carries, in order. */
export const EVIDENCE_KINDS = [
  "structure",
  "components_touched",
  "owners",
  "suggested_reviewers",
  "reaching_tests",
  "contracts",
  "cross_repo_consumers",
  "decisions_crossed",
  "health_delta",
  "provenance",
  "risk_score",
  "outcomes",
] as const;
export type EvidenceKind = (typeof EVIDENCE_KINDS)[number];
