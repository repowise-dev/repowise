/**
 * The agent prompt for one part: what the map found around it, what it could
 * not judge, and the task of mapping it before a change. Pure.
 */

import { bulletList, joinSections, numbered, preamble, WORKSPACE_ROLE, type PreambleParts } from "../../health/ai-prompts/shared";
import { dataWords, linkWords } from "./link-words";
import { SYSTEM_PAGE_COPY } from "./page-copy";
import type { AnswerRow, PartAnswers, SystemPart, SystemView } from "./system-view";
import type { Impact } from "./use-impact";

const PREAMBLE: PreambleParts = {
  role: WORKSPACE_ROLE,
  source: "The facts below come from repowise's system graph, which is built from code.",
  open: "the files behind each link in each repository",
  mcpTail:
    "Pull what repowise already computed before reading files by hand: `get_blast_radius` for cross-repo impact, `search_codebase` to find a route, table or symbol by name, `get_context([...])` for a file's skeleton, `get_risk([...])` before editing, and `get_why(...)` for the decision behind the current shape.",
};

/** Rows a section lists before it says how many it left out. */
const MAX_ROWS = 25;

export interface PartPromptArgs {
  part: SystemPart;
  view: SystemView;
  answers: PartAnswers;
  impact: Impact;
}

function section(title: string, lines: readonly string[], none: string, total = lines.length): string {
  const more = total - Math.min(lines.length, MAX_ROWS);
  const shown = [...lines.slice(0, MAX_ROWS), ...(more > 0 ? [`...and ${more} more not listed here`] : [])];
  return `\n## ${title}\n\n${lines.length ? bulletList(shown) : none}`;
}

function impactSection({ impact, view }: PartPromptArgs): string {
  const title = "What a change can affect";
  if (typeof impact === "string") return section(title, [], "Not loaded.");
  const none = impact.undetermined_targets?.length ? "Cannot tell: no link was found to or from this part." : "Nothing found that depends on it.";
  return section(
    title,
    impact.impacted.map((n) => `**${view.byId.get(n.id)?.label ?? n.name}** (\`${n.id}\`), ${n.distance === 1 ? "directly" : `${n.distance} steps away`}`),
    none,
    impact.total_impacted,
  );
}

export function buildPartPrompt(args: PartPromptArgs): string {
  const { part, view, answers } = args;
  const line = (words: (r: AnswerRow) => string) => (r: AnswerRow) => `**${view.byId.get(r.partner)!.label}** (\`${r.partner}\`), ${words(r)}`;
  const links = line((r) => linkWords(r.link, SYSTEM_PAGE_COPY));
  return joinSections([
    preamble("generic", PREAMBLE),
    `\n## Service: ${part.label} (\`${part.id}\`)\n\nLocation: \`${part.path ? `${part.repo} / ${part.path}` : part.repo}\``,
    section("Called by", answers.calledBy.map(links), "No caller found."),
    section("Calls", answers.calls.map(links), "No call found."),
    section("Data and queues", answers.data.map(line((r) => dataWords(r.link, part.id, SYSTEM_PAGE_COPY))), "None found."),
    impactSection(args),
    "\nAn empty section is a gap in what was read, not proof that no link exists.",
    "\n## Task\n\nBefore anyone changes this service, map what it exposes and who would feel a change. Do not edit code.",
    `\n## What I expect back\n\n${numbered([
      "The public surface: each route, topic and table others use, with the file and line on both sides.",
      "Callers the list above misses. Search each repository for this service's routes, topics and tables.",
      "Any link above that the code does not support, with the file you checked.",
      "The riskiest thing to change, and the tests in the calling repositories that would catch a break.",
    ])}`,
  ]);
}
