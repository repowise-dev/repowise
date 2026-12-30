/**
 * Overview page vocabulary.
 *
 * A small set of section-shaped primitives, kept here rather than in the web
 * app so downstream consumers get them unchanged.
 *
 * The rules they encode: group with hairlines and vertical rhythm instead of
 * cards, spend colour on one accent plus the health bands and nothing else,
 * keep a wide type scale so hierarchy does not depend on borders, and put a
 * sentence next to every figure — a number with no frame is not information.
 */

export { OverviewSection, SectionLink } from "./section";
export type { OverviewSectionProps } from "./section";

export { indexFreshness, RepoIdentityHeader } from "./repo-identity-header";
export type { IndexFreshness, RepoIdentityHeaderProps, RepoIdentityMeta } from "./repo-identity-header";

export { RepoAvatar, githubOwnerFromRemote } from "./repo-avatar";
export { remoteWebUrl } from "../lib/github";
export type { RepoAvatarProps } from "./repo-avatar";

export { RepoRows } from "./repo-rows";
export { REPO_ROWS_COPY } from "./repo-rows";
export type { RepoRow, RepoRowActivity, RepoRowsCopy, RepoRowsProps } from "./repo-rows";

export { HealthLede } from "./health-lede";
export type { HealthLedeCopy, HealthLedeProps } from "./health-lede";

export { ReadsColumn } from "./reads-column";
export type { ReadItem, ReadBarSegment } from "./reads-column";

export { BRIEFING_TOP, ChangeBriefing } from "./written-briefing";
export type { BriefingSheetState, ChangeBriefingProps, OlderBriefing } from "./written-briefing";
export { BreakRows, BriefingProvider, ChangeBriefingSkeleton, ChangeRows } from "./change-briefing";
export type { BriefingLinks, BriefingView } from "./change-briefing";
export {
  BRIEFING_TEXT_KEYS,
  breaksSummary,
  briefingEnglish,
  changesPending,
  isOutsideComponents,
  noBreaksText,
  signalsText,
} from "./change-briefing-model";
export type {
  BreakRow,
  Briefing,
  BriefingBreakGroup,
  BriefingStory,
  BriefingText,
  BriefingTextKey,
} from "./change-briefing-model";

export { ChangeLine } from "./change-line";
export type { ChangeLineCopy, ChangeLineProps, ChangeStat } from "./change-line";

export { CommitRows, DecisionRows } from "./activity-lists";
export type { CommitRow, DecisionRow } from "./activity-lists";

export { AttentionAreas } from "./attention-areas";
export type { AttentionAreasCopy } from "./attention-areas";
export type { AttentionSectionCopy } from "./attention-section";
export { AttentionRows } from "./attention-rows";
export { AttentionSources } from "./attention-sources";
export type { AttentionRowItem } from "./attention-rows";

export { HotspotTable } from "./hotspot-table";
export { actionHref } from "./action-href";
export { NextActions, renderActionTitle } from "./next-actions";
export type { NextActionsCopy, NextActionsProps } from "./next-actions";
export { ExploreList } from "./explore-list";
export { ExploreCards } from "./explore-cards";
export type { ExploreCard, ExploreCardsProps } from "./explore-cards";
export type { ExploreEntry } from "./explore-list";
export { LanguageBar } from "./language-bar";

export { Snapshot, SNAPSHOT_COPY, buildSnapshotFigures } from "./snapshot";
export type { SnapshotCopy, SnapshotFigure, SnapshotPrompt, SnapshotPrompts, SnapshotProps } from "./snapshot";
export { WeekChangeLine, WEEK_CHANGE_COPY, weekChange, weekMoved, weekStart } from "./week-change";
export type { WeekChange, WeekChangeCopy } from "./week-change";
export { NextStepCard, NEXT_STEP_COPY, nextStep } from "./next-step-card";
export type { NextStep, NextStepCardProps, NextStepCopy } from "./next-step-card";

export { OverviewBody } from "./overview-body";
export { OVERVIEW_BODY_COPY } from "./overview-body";
export type { OverviewBodyCopy, OverviewBodyProps, OverviewBodySlots } from "./overview-body";

export {
  buildChangeStats,
  buildExplore,
  buildExploreCards,
  buildLanguageDistribution,
  buildReads,
  buildRibbon,
  COVERAGE_ADD_COMMAND,
  docPageCount,
  hasActNow,
  previousSnapshotAt,
  resolveOverviewRoutes,
} from "./overview-model";
export type {
  ExploreEntryKey,
  InventoryCopy,
  OverviewModelCopy,
  OverviewRoutes,
  ResolvedOverviewRoutes,
} from "./overview-model";
