import { apiGet, apiPost } from "./client";
import type {
  BlastRadiusRequest,
  BlastRadiusResponse,
  ChangeBlastRadiusRequest,
  ChangeBlastRadiusResponse,
  ChangeCandidatesResponse,
  ChangeHealthCheckResponse,
  ChangeReviewResponse,
} from "@repowise-dev/types/blast-radius";

export type {
  DirectRiskEntry,
  TransitiveEntry,
  CochangeWarning,
  ReviewerEntry,
  BlastRadiusResponse,
  BlastRadiusRequest,
  AffectedSignal,
  ChangeCandidate,
  ChangeCandidatesResponse,
  ChangeBlastRadiusRequest,
  ChangeBlastRadiusResponse,
  ChangeHealthCheckResponse,
  ChangeReviewResponse,
  HealthCheckFinding,
} from "@repowise-dev/types/blast-radius";

export async function analyzeBlastRadius(
  repoId: string,
  body: BlastRadiusRequest,
): Promise<BlastRadiusResponse> {
  return apiPost<BlastRadiusResponse>(
    `/api/repos/${repoId}/blast-radius`,
    body,
  );
}

/**
 * Changes to pick: uncommitted work, branches ahead of the default branch, recent commits.
 * `warm: false` skips reviewing the default change ahead of the page's request.
 */
export async function listBlastRadiusChanges(
  repoId: string,
  options?: { warm?: boolean },
): Promise<ChangeCandidatesResponse> {
  const query = options?.warm === false ? "?warm=false" : "";
  return apiGet<ChangeCandidatesResponse>(`/api/repos/${repoId}/blast-radius/changes${query}`);
}

/** Blast radius of one listed change, with the reach edges and per-file signals a drawing needs. */
export async function analyzeChangeBlastRadius(
  repoId: string,
  body: ChangeBlastRadiusRequest,
): Promise<ChangeBlastRadiusResponse> {
  return apiPost<ChangeBlastRadiusResponse>(`/api/repos/${repoId}/blast-radius/change`, body);
}

/** One listed change's score and tests on their own, so the page shows the blast radius first. */
export async function reviewChange(repoId: string, changeId: string): Promise<ChangeReviewResponse> {
  return apiPost<ChangeReviewResponse>(`/api/repos/${repoId}/blast-radius/change/review`, { change_id: changeId });
}

/** Where one listed change's review reads as Markdown for a coding agent; a link, not a fetch. */
export function changeReviewMarkdownPath(
  repoId: string,
  input: { changeId: string; maxDepth: number; healthCheck: boolean },
): string {
  const query = new URLSearchParams({ change_id: input.changeId, max_depth: String(input.maxDepth) });
  if (input.healthCheck) query.set("health_check", "true");
  return `/api/repos/${encodeURIComponent(repoId)}/blast-radius/change.md?${query.toString()}`;
}

/** `repowise health check` on one listed change, run on demand (it reads both sides from git). */
export async function checkChangeHealth(repoId: string, changeId: string): Promise<ChangeHealthCheckResponse> {
  return apiPost<ChangeHealthCheckResponse>(`/api/repos/${repoId}/blast-radius/health-check`, { change_id: changeId });
}
