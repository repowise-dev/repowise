/**
 * The one-line verdict a change review leads with: a word, and the fact that
 * earned it. Pure, so the screen and the review prompt say the same thing.
 *
 * It never claims a change is safe. "Needs tests" when a changed file has no
 * test, "Look first" when a changed file changes often or has poor health,
 * many files depend on the change, or files that usually move with it were
 * left out; otherwise "Small change" or "Contained", with the size of it. It
 * names no next step: the numbered blocks under it are the next steps.
 *
 * The Markdown review for agents says the same verdict from the server
 * (`repowise/server/review_markdown.py`); change the two together.
 */

import { isWeak, type FileMarks, type Reach } from "./blast-map-model";
import { formatNumber } from "../lib/format";

export type ReviewTone = "calm" | "look";

export interface ReviewStatus {
  tone: ReviewTone;
  word: string;
  /** The fact that earned the word, so the state never rests on the dot's colour. */
  reason: string;
}

/** Above this many dependent files a change reads as broad, whatever its band. */
const WIDE_REACH = 200;
const SMALL_FILES = 3;
const SMALL_REACH = 25;

/** `n word` with an `s` past one, the number grouped. */
export function count(n: number, word: string, plural = `${word}s`): string {
  return `${formatNumber(n)} ${n === 1 ? word : plural}`;
}

/** A figure above the fold: exact up to a thousand, then "2,000+", never more digits than meaning. */
export function roughCount(n: number): string {
  return n < 1000 ? formatNumber(n) : `${formatNumber(Math.floor(n / 1000) * 1000)}+`;
}

export interface ReviewFacts {
  reach: Reach;
  /** Every path the change touches, analyzed or not. */
  total: number;
  testsTotal: number;
  /** Distinct files that usually change with these and are left out. */
  missingPartners: number;
  band: "localized" | "moderate" | "broad";
  /** The test selection could not narrow the suite: the whole of it is to run. */
  runAll?: boolean;
  /** The tests are still being selected, so no count is claimed yet. */
  testsPending?: boolean;
}

function lookReason(f: ReviewFacts): string | null {
  const marked = (m: FileMarks) => m.isHotspot || isWeak(m);
  const risky = f.reach.changed.filter(marked).length;
  if (risky > 0) {
    // Look at first lists the marked files one import away too, so the reason counts them.
    const near = f.reach.files.filter((m) => m.depth === 1 && marked(m)).length;
    const head = `${count(risky, "changed file")} ${risky === 1 ? "changes" : "change"} often or ${risky === 1 ? "has" : "have"} poor health`;
    if (near === 0) return `${head}.`;
    return `${head}, and ${count(near, "file")} one import away ${near === 1 ? "does" : "do"} too.`;
  }
  if (f.band === "broad" || f.reach.filesTotal > WIDE_REACH)
    return `${roughCount(f.reach.filesTotal)} source ${f.reach.filesTotal === 1 ? "file imports" : "files import"} the changed files.`;
  if (f.missingPartners > 0)
    return `${count(f.missingPartners, "file")} that usually ${f.missingPartners === 1 ? "changes" : "change"} with these ${f.missingPartners === 1 ? "is" : "are"} not in it.`;
  return null;
}

export function reviewStatus(f: ReviewFacts): ReviewStatus {
  const untested = f.reach.changed.filter((m) => m.untested).length;
  if (untested > 0)
    return {
      tone: "look",
      word: "Needs tests",
      reason: `${count(untested, "changed file")} with no test found.`,
    };
  const look = lookReason(f);
  if (look) return { tone: "look", word: "Look first", reason: look };
  const small = f.total <= SMALL_FILES && f.reach.filesTotal <= SMALL_REACH;
  const tests = f.testsPending
    ? "its tests still being selected"
    : f.runAll
    ? "the whole test suite to run"
    : f.testsTotal > 0
      ? `${count(f.testsTotal, "test")} to run`
      : "no test found to run";
  return {
    tone: "calm",
    word: small ? "Small change" : "Contained",
    reason: `${count(f.total, "file")} changed, ${tests}.`,
  };
}
