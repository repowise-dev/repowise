/**
 * Runtime evidence: what stored profile runs measured, and on what basis.
 *
 * Generated from the server's response models
 * (`packages/server/src/repowise/server/schemas/runtime_evidence.py`) for
 * `GET /api/repos/{id}/evidence/status`, `/evidence/runs`,
 * `/evidence/measured`, `/evidence/functions` and `/evidence/errors`
 * (production error groups: each error workload's newest run, then its groups
 * most users first; counts are the window's, the route, release and
 * `raised_in` are one sample event's). Every measured value names
 * its basis: workload class and name, commit, age and samples. Shares are
 * fractions of the run (0-1) with an interval where the run counted samples;
 * `repo_self_share` is how much of the run repo code itself explains. No row
 * means unknown, never zero.
 */
export type {
  BenchmarkGroup,
  BenchmarkRow,
  BenchmarkRun,
  CostCluster,
  CostClusterTest,
  CostConcentration,
  CostFixture,
  CostGroup,
  DurationBucket,
  ErrorGroup,
  ErrorRun,
  ErrorWindow,
  ErrorsResponse,
  EvidenceRunSummary,
  EvidenceRunsResponse,
  EvidenceStatusResponse,
  EvidenceUnits,
  MeasuredFunction,
  MeasuredFunctionsResponse,
  MeasuredGroup,
  MeasuredOwner,
  MeasuredResponse,
  MeasuredRow,
  MeasuredRun,
  ProductionWindow,
  RouteFacts,
  RouteGroup,
  RouteRow,
  RouteRun,
  SlowTest,
  StatementFacts,
  StatementGroup,
  StatementRow,
  StatementRun,
  SuiteCost,
  SuiteCostResponse,
  SuiteFileTime,
  SuiteSummary,
  UnattributedRoutes,
  UnattributedStatements,
} from "./generated/http.js";

import type { ErrorsResponse, EvidenceStatusResponse } from "./generated/http.js";

/** Whether anything is ranked, or why not. */
export type EvidenceStatusToken = EvidenceStatusResponse["status"];

/** Whether a production error run is stored. */
export type ErrorsStatusToken = ErrorsResponse["status"];
