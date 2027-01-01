import { deadCodeRiskFactorLabel } from "@repowise-dev/types/dead-code";

import {
  bulletList,
  closingSections,
  joinSections,
  pluralS,
  preamble,
  repoSuffix,
  type AiPromptFlavor,
} from "./shared";
import { formatNumber } from "../../lib/format";

// ─────────────────────────────────────────────────────────────────────
// Dead-code prompt: remove what is safe to delete, investigate the rest
// ─────────────────────────────────────────────────────────────────────

export interface DeadCodePromptFinding {
  file_path: string;
  symbol_name?: string | null;
  kind?: string | null;
  reason?: string | null;
  lines?: number | null;
  confidence?: number | null;
  risk_factors?: string[] | null;
  /** The engine's verdict. Anything but `true` is for review and never listed for deletion. */
  safe_to_delete?: boolean | null;
  /** Why deletion is withheld, for a finding for review. */
  review_reason?: string | null;
}

export interface BuildDeadCodePromptOptions {
  findings: DeadCodePromptFinding[];
  flavor?: AiPromptFlavor;
  repoName?: string;
}

// Files listed by name; the rest are counted so the scope stays visible.
const MAX_DEAD_CODE_FILES = 20;

const SAFE_CONSTRAINTS = [
  "**Verify before deleting.** Static analysis found no use; it did not prove there is none. Search the whole repo (including config, DI containers, string-based imports, templates, and tests) for every symbol before removing it.",
  "Delete in small, reviewable commits grouped by area — not one giant sweep. Keep each commit independently revertible.",
  "Run the full test suite (and a build/type-check) after each group. If anything fails, the symbol wasn't dead — restore it and note why.",
  "Remove now-orphaned imports, fixtures, and tests that only existed for the deleted code.",
];

const REVIEW_CONSTRAINTS = [
  "**Do not delete anything listed for review.** Something speaks against each of those deletions. Find out whether the code is used, and report what you found.",
];

const SHARED_CONSTRAINTS = [
  "Watch for dynamic access: reflection, `getattr`/`importlib`, dependency-injection registries, plugin discovery, serialization, and public-API re-exports can use code that looks unreferenced.",
  "If a finding turns out to be reachable, mark it as a false positive in your summary.",
];

const SAFE_EXPECTED = [
  "A short plan grouping the deletions into safe, independently-revertible commits.",
  "The deletions themselves, with the cross-repo search you ran to confirm each one is unused.",
  "The test/build result after each group.",
];

const REVIEW_EXPECTED = [
  "For each finding for review: used, unused or cannot tell, with the reference or the searches that show it. I decide what is deleted.",
];

const SHARED_EXPECTED = ["A list of the false positives, with the reference that keeps each one alive."];

type FileGroup = [path: string, findings: DeadCodePromptFinding[]];

function reclaimableLines(findings: DeadCodePromptFinding[]): number {
  return findings.reduce((s, f) => s + (f.lines ?? 0), 0);
}

/** Findings grouped per file, the file with the most reclaimable lines first. */
function groupByFile(findings: DeadCodePromptFinding[]): FileGroup[] {
  const byFile = new Map<string, DeadCodePromptFinding[]>();
  for (const f of findings) {
    byFile.set(f.file_path, [...(byFile.get(f.file_path) ?? []), f]);
  }
  return Array.from(byFile.entries()).sort(
    (a, b) => reclaimableLines(b[1]) - reclaimableLines(a[1]),
  );
}

function fileEntry([path, fs]: FileGroup): string {
  const symbols = fs.map((f) => f.symbol_name).filter(Boolean).join(", ");
  const kinds = Array.from(new Set(fs.map((f) => f.kind).filter(Boolean)));
  const reason = fs.map((f) => f.reason).filter(Boolean)[0];
  // Each reason belongs to one symbol, so a file with several names them.
  const withheld = fs
    .filter((f) => f.review_reason)
    .map((f) => (fs.length > 1 && f.symbol_name ? `${f.symbol_name}: ` : "") + f.review_reason);
  const risk = Array.from(new Set(fs.flatMap((f) => f.risk_factors ?? [])));
  return [
    `- \`${path}\`${symbols ? ` — ${symbols}` : ""}`,
    kinds.length ? `  - Kind: ${kinds.join(", ")}` : null,
    reason ? `  - Why flagged: ${reason}` : null,
    withheld.length ? `  - Why not safe to delete: ${withheld.join("; ")}` : null,
    // The reason names the risk where the host sends one.
    risk.length && !withheld.length
      ? `  - Runtime-load risk to rule out first: ${risk.map(deadCodeRiskFactorLabel).join(", ")}`
      : null,
  ]
    .filter(Boolean)
    .join("\n");
}

/** One group of the prompt: its files, the largest first, under its own heading. */
function groupSection(heading: string, findings: DeadCodePromptFinding[]): string[] {
  if (findings.length === 0) return [];
  const files = groupByFile(findings);
  const hidden = files.length - MAX_DEAD_CODE_FILES;
  return [
    `## ${heading} (largest first)`,
    "",
    files.slice(0, MAX_DEAD_CODE_FILES).map(fileEntry).join("\n"),
    hidden > 0
      ? `…and ${hidden} more file${pluralS(hidden)} in this group (open the dead-code report in repowise for the full list).`
      : "",
    "",
  ];
}

const numbered = (items: string[]) => items.map((item, i) => `${i + 1}. ${item}`);

function lastWord(flavor: AiPromptFlavor, deletes: boolean): string {
  const before = deletes ? "before you delete anything" : "before you call it unused";
  return flavor === "claude-code-mcp"
    ? `For each file, call \`get_risk([...])\` to see who still imports it and \`get_context([...])\` for its exported surface ${before} — repowise already mapped the dependency graph, so use it instead of grepping blind. A file with live dependents is not dead; surface that and skip it.`
    : `Start with the largest files. For each, run a repo-wide search for its name and every exported symbol ${before} — the analyzer can't see dynamic or string-based references. A file with live dependents is not dead; skip it and say so.`;
}

export function buildDeadCodeAiPrompt({
  findings,
  flavor = "generic",
  repoName,
}: BuildDeadCodePromptOptions): string {
  const safe = findings.filter((f) => f.safe_to_delete === true);
  const review = findings.filter((f) => f.safe_to_delete !== true);
  const count = (group: DeadCodePromptFinding[]) =>
    `**${group.length}** finding${pluralS(group.length)}, ${formatNumber(reclaimableLines(group))} lines`;

  return joinSections([
    preamble(flavor, {
      source: "The findings below come from repowise's dead-code analysis.",
      open: "the files they name",
      mcpTail: "Ask repowise's MCP tools who uses each symbol before you read by hand.",
    }),
    "",
    `## ${safe.length > 0 ? "Dead-code cleanup" : "Dead-code review"}${repoSuffix(repoName)}`,
    "",
    bulletList([
      ...(safe.length > 0 ? [`Safe to delete: ${count(safe)}`] : []),
      ...(review.length > 0 ? [`For review: ${count(review)}`] : []),
      "Source: repowise dead-code analysis.",
    ]),
    "",
    ...groupSection("Safe to delete: verify, then remove", safe),
    ...groupSection("For review: investigate, do not delete", review),
    ...closingSections(
      [
        ...(review.length > 0 ? REVIEW_CONSTRAINTS : []),
        ...(safe.length > 0 ? SAFE_CONSTRAINTS : []),
        ...SHARED_CONSTRAINTS,
      ],
      numbered([
        ...(safe.length > 0 ? SAFE_EXPECTED : []),
        ...(review.length > 0 ? REVIEW_EXPECTED : []),
        ...SHARED_EXPECTED,
      ]),
    ),
    lastWord(flavor, safe.length > 0),
  ]);
}
