/**
 * How a change's `review` block (the score and tests `repowise risk` and
 * `get_change_risk` give) reads on the Review page. Pure, so the screen and
 * the review prompt say the same thing.
 *
 * The one rule here: a lane that was not measured is said as not measured,
 * never left out, so a failed read never passes for a clean one.
 */

import type { ChangeReview, ChangeRiskBlock, ChangeTestsBlock } from "@repowise-dev/types/blast-radius";
import { describeDriver } from "../commits/risk-driver-breakdown";
import { count } from "./review-status";

export interface RiskLede {
  /** The rank in a few words, for a folded heading: "larger than 82% of recent commits" or "not ranked". */
  short: string;
  /** What the score means, in one sentence. */
  sentence: string;
  /** The strongest drivers that raised it, or null. */
  drivers: string | null;
  /** The scale, with the raw score. */
  detail: string;
}

/**
 * The change's size, led by what it means: a rank against this repo's own
 * commits. With too few commits to rank against it says "not ranked", never
 * the raw 0-10 score in its place; the score stays in `detail`.
 */
export function riskLede(risk: ChangeRiskBlock): RiskLede {
  const score = risk.score.toFixed(1);
  const ranked = risk.risk_percentile != null;
  const pct = ranked ? Math.round(risk.risk_percentile!) : null;
  const raising = risk.drivers.filter((d) => d.value !== null && d.contribution > 0).slice(0, 2);
  return {
    short: ranked ? `larger than ${pct}% of recent commits` : "not ranked",
    sentence: ranked
      ? `Larger than ${pct}% of this repo's recent commits, by size and spread.`
      : `Not ranked: ${count(risk.baseline_sample_size, "scored commit")} in this repo, too few to rank against.`,
    drivers: raising.length > 0 ? `Mostly ${raising.map(describeDriver).join(" and ")}.` : null,
    detail: `Change size ${score} of 10 on a fixed scale calibrated across other repositories. It measures the diff's size and spread, not bugs.`,
  };
}

/** One area the review could not check fully, and why, in words. */
export interface Lane {
  key: string;
  name: string;
  why: string;
}

/** Where the health check stands for the change on screen. */
export type HealthLane = "unsupported" | "unknown" | "not_run" | "running" | "done" | "error" | "not_a_change";

export interface LaneFacts {
  /** The `review` block; undefined for a hand-picked file set, null when the server could not build one. */
  review: ChangeReview | null | undefined;
  reviewUnavailable?: string | null | undefined;
  /** The review is still being read: it is not a lane that went unmeasured. */
  reviewPending?: boolean | undefined;
  health: HealthLane;
  /** Changed files new since the last index run. */
  notIndexed: number;
}

function testsLane(t: ChangeTestsBlock): Lane | null {
  const lane = (why: string): Lane => ({ key: "tests", name: "Test selection", why });
  if (t.status === "selected") return null;
  if (t.status === "degraded") return lane("partly, the index is behind");
  if (t.status === "run_all") return lane("could not narrow the list");
  return lane("it did not run");
}

function riskLanes(risk: ChangeRiskBlock): Lane[] {
  const out: Lane[] = [];
  if (risk.risk_percentile == null)
    out.push({ key: "rank", name: "Change size", why: `not ranked, only ${count(risk.baseline_sample_size, "scored commit")} to rank against` });
  if (!risk.fix_history.available)
    out.push({ key: "fixes", name: "Earlier bug fixes in these files", why: "the index holds no fix history" });
  return out;
}

const HEALTH_LANE: Partial<Record<HealthLane, string>> = {
  unsupported: "this server has no checkout to read both sides of the change from",
  unknown: "the list of changes did not load, and it says whether this server can run it",
  not_run: "not run on this change yet",
  error: "the health check failed, its error is under Health check",
};

const REVIEW = { key: "review", name: "Change size and test selection" };

function reviewLanes(f: LaneFacts): Lane[] {
  // Listed once it answers, if any of it went unmeasured.
  if (f.reviewPending) return [];
  if (f.review === undefined) return [{ ...REVIEW, why: "a picked set of files has no diff to score" }];
  if (f.review === null)
    return [{ ...REVIEW, why: f.reviewUnavailable?.replace(/\.$/, "") || "the server did not score this change" }];
  const tests = testsLane(f.review.tests);
  return [...riskLanes(f.review.risk), ...(tests ? [tests] : [])];
}

/**
 * The areas that were not measured, or only in part, in a fixed order. A
 * lane that measured cleanly is not listed: that is not news, and a lane that
 * did not measure is the one thing a reader cannot infer from the rest.
 */
export function notMeasured(f: LaneFacts): Lane[] {
  const out = reviewLanes(f);
  if (f.notIndexed > 0)
    out.push({ key: "index", name: "Reach, health and owners", why: `${count(f.notIndexed, "changed file")} newer than the index` });
  const health = HEALTH_LANE[f.health];
  if (health) out.push({ key: "health", name: "Code health", why: health });
  return out;
}
