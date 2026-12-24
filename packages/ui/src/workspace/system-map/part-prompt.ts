/**
 * The agent prompt for one part: what the map found around it, what it could
 * not judge, and the task of mapping it before a change. Pure.
 */

import { bulletList, joinSections, numbered, preamble, WORKSPACE_ROLE, type PreambleParts } from "../../health/ai-prompts/shared";
import { dataWords, linkWords, otherWords, topicGaps, traceWords } from "./link-words";
import { SYSTEM_PAGE_COPY } from "./page-copy";
import { questionsFor, type AnswerRow, type PartAnswers, type SystemPart, type SystemView } from "./system-view";
import { traceFrom } from "./trace";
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
  /** What was not read in the part's repository, one sentence each. */
  unread?: readonly string[];
}

function section(title: string, lines: readonly string[], none: string): string {
  const more = lines.length - Math.min(lines.length, MAX_ROWS);
  const shown = [...lines.slice(0, MAX_ROWS), ...(more > 0 ? [`...and ${more} more not listed here`] : [])];
  return `\n## ${title}\n\n${lines.length ? bulletList(shown) : none}`;
}

/** The steps the map shows for a change to the part. */
function impactSection({ part, impact, view, answers }: PartPromptArgs): string {
  const trace = traceFrom(view, part.id, "change", impact);
  const away = (step: number) => (step === 1 ? "directly" : `${step} steps away`);
  const lines = [
    ...trace.steps.slice(1).flatMap((ids, i) => ids.map((id) => `${named(view.byId.get(id)!)}, ${away(i + 1)}`)),
    ...trace.beside.map(({ id, name, distance }) => `**${name}** (\`${id}\`), ${away(distance)}`),
  ];
  const said = typeof impact === "string" && impact !== "none" ? "Not loaded." : traceWords("change", trace, impact, answers, SYSTEM_PAGE_COPY);
  return section("What a change can affect", lines, said);
}

/** Only a service id means something to the tools; a topic or a store has none. */
const named = (p: SystemPart) => (p.service ? `**${p.label}** (\`${p.service}\`)` : `**${p.label}**`);

export function buildPartPrompt(args: PartPromptArgs): string {
  const { part, view, answers, unread = [] } = args;
  const line = (words: (r: AnswerRow) => string) => (r: AnswerRow) => `${named(view.byId.get(r.partner)!)}, ${words(r)}`;
  const kind = SYSTEM_PAGE_COPY.kind(part.kind);
  const asks = questionsFor(part.kind);
  const read = part.run?.evidence[0];
  const declares = view.declared.get(part.id)?.declares ?? [];
  const links = line((r) => linkWords(r.link, SYSTEM_PAGE_COPY));
  return joinSections([
    preamble("generic", PREAMBLE),
    `\n## ${kind}: ${part.label}${part.service ? ` (\`${part.service}\`)` : ""}\n\nLocation: \`${[part.repo, part.path].filter(Boolean).join(" / ") || "outside the repositories"}\`${read ? `\n\nRead from: \`${[read.repo, read.file].filter(Boolean).join("/")}${read.line ? `:${read.line}` : ""}\` (${read.says})` : ""}`,
    asks.calledBy ? section("Called by", answers.calledBy.map(links), "No caller found.") : "",
    asks.calls ? section("Calls", answers.calls.map(links), "No call found.") : "",
    asks.data ? section("Data and queues", [...answers.data.map(line((r) => dataWords(r.link, part.id, SYSTEM_PAGE_COPY))), ...topicGaps(part, answers.data, SYSTEM_PAGE_COPY)], "None found.") : "",
    answers.outside.length ? section("Outside systems, found in code", answers.outside.map(links), "") : "",
    declares.length ? section("Packages its manifest declares", declares.map((d) => `**${d.name}** (\`${d.folder || "."}\`)`), "") : "",
    answers.others.length ? section("Also linked by", answers.others.map(line((r) => otherWords(r.link, part.id, SYSTEM_PAGE_COPY))), "") : "",
    impactSection(args),
    unread.length ? section("Not read in its repository", unread, "") : "",
    "\nAn empty section is a gap in what was read, not proof that no link exists.",
    "\n## Task\n\nBefore anyone changes it, map what it exposes and who would feel a change. Do not edit code.",
    `\n## What I expect back\n\n${numbered([
      "The public surface: each route, topic and table others use, with the file and line on both sides.",
      "Callers the list above misses. Search each repository for its routes, topics and tables.",
      "Any link above that the code does not support, with the file you checked.",
      "The riskiest thing to change, and the tests in the calling repositories that would catch a break.",
    ])}`,
  ]);
}
