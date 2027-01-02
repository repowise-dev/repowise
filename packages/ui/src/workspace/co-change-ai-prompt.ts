/**
 * Agent prompts for cross-repo co-changes: one file pair, and one repository
 * pair with its first file pairs as evidence.
 *
 * Same shape as the health and contract builders (role, evidence, tasks,
 * constraints, what to hand back). Co-change is a work pattern read from git
 * history, not a declared dependency, so every prompt asks the agent to find
 * the shared concept first and only then decide whether a contract, a shared
 * type or a generated client should replace the manual lockstep.
 */

import {
  bulletList,
  closingSections,
  joinSections,
  preamble,
  verifySection,
  WORKSPACE_ROLE,
  type AiPromptFlavor,
  type PreambleParts,
} from "../health/ai-prompts/shared";
import type { WorkspaceCoChangeEntry } from "@repowise-dev/types/workspace";
import {
  gapPhrase,
  noContractSentence,
  MAX_COMMIT_PAIRS,
  mayBeCoincidence,
  SESSION_WINDOW_HOURS,
  capRule,
  type CoChangeCaps,
  type CoChangeStructureFacts,
  type NearbyCommitPair,
} from "./co-change-facts";

/** File pairs listed in a repository-pair prompt before the rest become a count. */
export const MAX_PROMPT_PAIRS = 15;

const PREAMBLE_PARTS: PreambleParts = {
  role: WORKSPACE_ROLE,
  source:
    "The evidence below is a work pattern repowise mined from git history: files in different repositories that the same author changed in the same work sessions. It is not a verified dependency.",
  open: "the files it names",
  mcpTail:
    "Pull what repowise already computed before re-reading by hand: `get_context([...])` for a file's skeleton, `get_risk([...])` for its co-change partners and test gaps, `get_why(...)` for the decision behind its shape, `search_codebase` to find a type or route by name, and `get_blast_radius` for which services a change reaches.",
};

/** Co-change evidence lives in history, so the read-first flavors also read
 *  the commits; the MCP flavor gets them from `get_risk`. */
const GIT_LOG: Record<AiPromptFlavor, string> = {
  generic: "Run `git log` on each file in its own repository and read the commits that touched it before you conclude anything.",
  "claude-code": "Run `git log` on each file in its own repository to read the commits that touched it.",
  "claude-code-mcp": "",
  cursor: "Run `git log` on each file in its own repository to read the commits that touched it.",
};

function coChangePreamble(flavor: AiPromptFlavor): string {
  const lead = preamble(flavor, PREAMBLE_PARTS);
  return GIT_LOG[flavor] ? `${lead} ${GIT_LOG[flavor]}` : lead;
}

function where(repo: string, file: string): string {
  return `\`${repo}\` \`${file}\``;
}

function pct(v: number): string {
  return `${Math.round(v * 100)}%`;
}

function sessions(n: number): string {
  return `${n} shared work ${n === 1 ? "session" : "sessions"}`;
}

// ---------------------------------------------------------------------------
// One file pair
// ---------------------------------------------------------------------------

/** What the per-repo git index says about one side, when it was fetched. */
export interface CoChangeFileFacts {
  commits90d?: number | null;
  churnPercentile?: number | null;
  priorFixes?: number | null;
  isHotspot?: boolean | null;
}

export interface BuildCoChangePairPromptOptions {
  pair: WorkspaceCoChangeEntry;
  flavor?: AiPromptFlavor;
  structure?: CoChangeStructureFacts | null;
  sourceFacts?: CoChangeFileFacts | null;
  targetFacts?: CoChangeFileFacts | null;
  commits?: NearbyCommitPair[];
}

function factsTail(f: CoChangeFileFacts | null | undefined): string {
  if (!f) return "";
  const parts = [
    f.commits90d != null ? `${f.commits90d} commits in 90 days` : null,
    f.churnPercentile != null ? `churn percentile ${Math.round(f.churnPercentile)}` : null,
    f.priorFixes ? `${f.priorFixes} prior bug fixes` : null,
    f.isHotspot ? "a hotspot" : null,
  ].filter(Boolean);
  return parts.length ? ` (${parts.join(", ")})` : "";
}

function structureLine(pair: WorkspaceCoChangeEntry, s: CoChangeStructureFacts | null | undefined) {
  if (!s) return "Declared link: not checked. Look for a contract or shared package between them yourself.";
  if (s.pairLinks.length > 0) {
    const ids = s.pairLinks
      .slice(0, 5)
      .map((l) => `\`${l.contract_id}\` (${l.contract_type}, ${l.provider_repo} provides, ${l.consumer_repo} consumes)`)
      .join("; ");
    return `Declared link: these files are joined by ${s.pairLinks.length === 1 ? "a contract" : `${s.pairLinks.length} contracts`}: ${ids}. The co-change is at least partly explained; judge whether the contract is the right shape.`;
  }
  return `Declared link: **none**. ${noContractSentence(pair, s, (r) => `\`${r}\``)}`;
}

function commitLine(c: NearbyCommitPair, pair: WorkspaceCoChangeEntry): string {
  const day = c.source.date.slice(0, 10);
  const msg = (m?: string | null) => (m ? ` "${m.split("\n")[0]}"` : "");
  return `${day}: \`${pair.source_repo}\` ${c.source.sha.slice(0, 8)}${msg(c.source.message)} and \`${pair.target_repo}\` ${c.target.sha.slice(0, 8)}${msg(c.target.message)} (${c.source.author ?? "same author"}, ${gapPhrase(c.gapHours)})`;
}

export function buildCoChangePairAiPrompt({
  pair,
  flavor = "generic",
  structure,
  sourceFacts,
  targetFacts,
  commits = [],
}: BuildCoChangePairPromptOptions): string {
  const a = where(pair.source_repo, pair.source_file);
  const b = where(pair.target_repo, pair.target_file);
  const shownCommits = commits.slice(0, MAX_COMMIT_PAIRS);

  const closer =
    flavor === "claude-code-mcp"
      ? `Call \`get_context(['${pair.source_file}'])\` in \`${pair.source_repo}\` and \`get_context(['${pair.target_file}'])\` in \`${pair.target_repo}\`, \`get_risk([...])\` on each for its other co-change partners and test gaps, \`get_why(...)\` for any decision that governs either file, and \`get_blast_radius\` for what else in the workspace a change to either reaches. Don't restructure until you can name why they move together.`
      : `Read both files, then run \`git log\` for each in its own repository around the shared dates. The session count is a symptom; find the shared concept driving it before you change anything.`;

  return joinSections([
    coChangePreamble(flavor),
    "",
    "## Two files that change together across repositories",
    "",
    bulletList([
      `File A: ${a}${factsTail(sourceFacts)}`,
      `File B: ${b}${factsTail(targetFacts)}`,
      `Shared work sessions: **${pair.frequency}** (the same author changed both, with commits in the two repositories no more than ${SESSION_WINDOW_HOURS} hours apart)`,
      `Strength: **${pct(pair.strength)}**, the recency-weighted share of the less active file's work sessions that also touched the other. A work-pattern signal, not a verified dependency.`,
      pair.last_date ? `Last changed together: ${pair.last_date.slice(0, 10)}` : null,
      structureLine(pair, structure),
      "Source: repowise cross-repo co-change mining over each repository's git history. Treat it as a lead.",
    ]),
    "",
    shownCommits.length > 0
      ? joinSections([
          "## Commits close together",
          "",
          bulletList(shownCommits.map((c) => commitLine(c, pair))),
          "",
          "Reconstructed from each file's recent significant commits. Shared sessions are counted, but the commits that formed them are not recorded, so some may be missing.",
          "",
        ])
      : "",
    "## What to find out",
    "",
    "1. Why do these two files change together? Read both and the commits that touched them in the same sessions, then name the shared concept: a wire type, an API shape, a config key, documentation of code, generated output, or something else.",
    "2. Is the lockstep manual? If one file restates what the other defines (a schema retyped by hand, a route described in prose, a client written against a server), decide whether a declared contract, a shared type package, or a generated client or document should own it so the second edit disappears.",
    "3. If the coupling is legitimate and cheap to keep (documentation that must track code), say so and propose the lightest guard: a test, a CI check, or a note in each file naming its partner.",
    "",
    verifySection(null, [pair.source_file, pair.target_file]),
    "",
    ...closingSections(
      [
        "**Diagnose before changing.** Name the shared concept and cite the lines on both sides before proposing anything.",
        ...(structure?.pairLinks.length === 0 && mayBeCoincidence(pair)
          ? []
          : ["**When you edit either file, check the other in the same change.** Until the coupling is removed, a change to one is half a change."]),
        "Keep the contract between the repositories stable. Do not move code across a repository boundary without saying why the boundary is wrong.",
        "Preserve behavior. Add or update a test or check that fails when the two drift apart.",
        "If the evidence turns out to be coincidence (unrelated work in one sitting), say so and stop.",
      ],
      [
        "1. A verdict: the shared concept, and whether the coupling is accidental, legitimate but manual, or legitimate and fine.",
        "2. If manual: what should own the shared concept (contract, shared type, generated client or doc), where it would live, and the smallest safe first step.",
        "3. The first change, scoped, with the test or check that guards it.",
        "4. If the coupling stays: the one-line note to add to each file naming its partner.",
      ],
    ),
    closer,
  ]);
}

// ---------------------------------------------------------------------------
// One repository pair
// ---------------------------------------------------------------------------

export interface BuildCoChangeRepoPairPromptOptions {
  repo1: string;
  repo2: string;
  /** Every file pair shown for this repository pair, in the order of the page. The prompt keeps it. */
  pairs: WorkspaceCoChangeEntry[];
  flavor?: AiPromptFlavor;
  /** Which cap trimmed the mined pairs, when the server says. */
  caps?: CoChangeCaps | null;
}

/** Files that recur across several pairs: usually where the shared concept lives. */
function recurringFiles(pairs: WorkspaceCoChangeEntry[]): { repo: string; file: string; n: number }[] {
  const counts = new Map<string, { repo: string; file: string; n: number }>();
  for (const p of pairs) {
    for (const [repo, file] of [
      [p.source_repo, p.source_file],
      [p.target_repo, p.target_file],
    ] as const) {
      const key = `${repo}\u0000${file}`;
      const hit = counts.get(key) ?? { repo, file, n: 0 };
      hit.n += 1;
      counts.set(key, hit);
    }
  }
  return [...counts.values()]
    .filter((c) => c.n >= 2)
    .sort((a, b) => b.n - a.n || a.file.localeCompare(b.file))
    .slice(0, 8);
}

export function buildCoChangeRepoPairAiPrompt({
  repo1,
  repo2,
  pairs,
  flavor = "generic",
  caps,
}: BuildCoChangeRepoPairPromptOptions): string {
  const ranked = pairs; // in the order of the page
  const strongest = ranked.reduce((s, p) => Math.max(s, p.strength), 0);
  const shown = ranked.slice(0, MAX_PROMPT_PAIRS);
  const hidden = ranked.length - shown.length;
  const latest = ranked.reduce((d, p) => (p.last_date > d ? p.last_date : d), "");
  const hubs = recurringFiles(ranked);
  // A global cap may have trimmed any pair; the per-pair cap only one that filled it.
  const rule = caps ? capRule(caps) : null;
  const capped =
    rule !== null &&
    (caps!.truncatedBy === "total" || (caps!.perRepoPairCap != null && ranked.length >= caps!.perRepoPairCap));

  const closer =
    flavor === "claude-code-mcp"
      ? `Start with \`get_blast_radius\` on \`${repo1}\` and \`${repo2}\` to see what already connects them, then \`get_context\` and \`get_risk\` on the recurring files above. \`search_codebase\` for the type or route names you find on both sides. repowise already mapped the contracts and history; use it before grepping.`
      : "Start with the recurring files: they are usually where the shared concept lives. Read them in both repositories and the commits that changed them together before proposing anything.";

  return joinSections([
    coChangePreamble(flavor),
    "",
    "## Two repositories that change together",
    "",
    bulletList([
      `Repositories: \`${repo1}\` and \`${repo2}\``,
      `File pairs: **${ranked.length}**${capped ? ` (${rule}, so there are likely more)` : ""}`,
      ranked[0] ? `Strongest pair: ${pct(strongest)}` : null,
      latest ? `Latest shared session: ${latest.slice(0, 10)}` : null,
      "Source: repowise cross-repo co-change mining over git history. Treat it as a lead.",
    ]),
    "",
    "## File pairs, most shared sessions first, tests and docs last",
    "",
    shown
      .map(
        (p, i) =>
          `${i + 1}. ${where(p.source_repo, p.source_file)} with ${where(p.target_repo, p.target_file)}: ${pct(p.strength)}, ${sessions(p.frequency)}, last ${p.last_date.slice(0, 10)}`,
      )
      .join("\n"),
    hidden > 0 ? `...and ${hidden} more file pairs not listed.` : "",
    "",
    hubs.length > 0
      ? joinSections([
          "## Files that recur across pairs",
          "",
          bulletList(hubs.map((h) => `${where(h.repo, h.file)} appears in ${h.n} pairs`)),
          "",
        ])
      : "",
    "## What to find out",
    "",
    "1. Group the pairs by the concept they share (an API surface, a schema, a set of docs describing code, release plumbing).",
    "2. For each group, check whether a declared contract, shared package or generated client already covers it. If not, say whether one should, and what it would replace.",
    "3. Rank the groups by payoff: how often they force a second edit, and how bad a missed edit would be.",
    "",
    verifySection(null, hubs.map((h) => h.file)),
    "",
    ...closingSections(
      [
        "**Diagnose before changing.** Cite the lines on both sides for every group you name.",
        "Keep the contract between the repositories stable, and do not move code across the boundary without saying why the boundary is wrong.",
        "One group per change, each independently revertible, each with a test or check that fails when the two sides drift.",
        "Some groups will be coincidence or legitimate documentation upkeep. Say so and leave them.",
      ],
      [
        "1. The groups, each with its shared concept and the pairs that belong to it.",
        "2. For each: accidental, legitimate but manual, or legitimate and fine, with the reason.",
        "3. A ranked plan for the manual ones: what should own the concept, where, and the first step.",
      ],
    ),
    closer,
  ]);
}
