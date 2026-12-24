/** What a link is, in words: "6 routes", "sends 1 topic", "writes to it". Pure, no React. */

import type { SystemPageCopy } from "./page-copy";
import { folderBeside, type AnswerRow, type LinkFact, type NeighbourRow, type PartAnswers, type SystemLink, type SystemPart } from "./system-view";
import type { Trace, TraceMode } from "./trace";
import type { Impact } from "./use-impact";

/** The routes, topics or tables behind a link; its links when the list of those was cut; or that only configuration names the other end. */
function factWords(fact: LinkFact, copy: SystemPageCopy): string {
  if (fact.atLeast) return copy.count("link", fact.weight);
  return fact.count ? copy.count(fact.unit, fact.count) : copy.fromConfig;
}

/** Calls before messages and data; a type this list does not know goes last. */
const TYPE_ORDER = ["code", "data", "topic", "socket", "grpc", "http"];

/** What a part provides: "7 routes, 3 tables". */
export function providesWords(part: SystemPart, copy: SystemPageCopy): string {
  return Object.entries(part.provides)
    .sort(([a], [b]) => TYPE_ORDER.indexOf(b) - TYPE_ORDER.indexOf(a))
    .map(([type, n]) => copy.provided(type, n))
    .join(", ");
}

/** Where a part is, as far as its name does not say it: "shop/apps/api", "apps/api" or "in shop". */
export function placeWords(part: SystemPart, repos: number, copy: SystemPageCopy): string | null {
  const folder = folderBeside(part);
  if (repos === 1 || !part.repo) return folder;
  if (folder) return `${part.repo}/${folder}`;
  return part.name === part.repo ? null : copy.inRepo(part.repo);
}

/** A neighbour's caption: what the one connection carries, or how many there are. */
export function neighbourWords(row: NeighbourRow, copy: SystemPageCopy): string {
  const [only, ...more] = row.links;
  return only && !more.length ? linkWords(only, copy) : copy.neighbourCount(row.links.length);
}

/** The caption of a link on a box, or in a list of calls. */
export function linkWords(link: SystemLink, copy: SystemPageCopy): string {
  return link.facts
    .map((f) => {
      const what = f.relation ? copy.relation(f.relation) : factWords(f, copy);
      return f.likely ? copy.likely(what) : what;
    })
    .join(", ");
}

/** The side of a topic with no row: nobody was found, or it is not known, which is not the same. */
export function topicGaps(part: SystemPart, rows: readonly AnswerRow[], copy: SystemPageCopy): string[] {
  if (part.run?.role !== "topic") return [];
  const has = (relation: LinkFact["relation"]) => rows.some((r) => r.link.facts.some((f) => f.relation === relation));
  const gaps: string[] = [];
  if (!has("publishes")) gaps.push(part.run?.unwritten ? copy.noSender : copy.sendersUnknown);
  if (!has("delivers")) gaps.push(part.run?.unread ? copy.noReader : copy.readersUnknown);
  return gaps;
}

/** The caption of a messages or data row, seen from the part it is listed under. */
export function dataWords(link: SystemLink, part: string, copy: SystemPageCopy): string {
  // To or from a topic or a store of its own, what the unit does is the whole answer.
  if (link.facts.some((f) => f.relation)) return linkWords(link, copy);
  if (link.role === "messages") return link.provider === part ? copy.publishesTo(linkWords(link, copy)) : copy.readsFrom(linkWords(link, copy));
  const what = link.facts.map((f) => factWords(f, copy)).join(", ");
  const said = link.user === part ? copy.usesTables(what) : copy.definesTables(what);
  return link.facts.every((f) => f.likely) ? copy.likely(said) : said;
}

/** The caption of what joins two parts without running between them. An import says which way it goes. */
export function otherWords(link: SystemLink, part: string, copy: SystemPageCopy): string {
  const what = linkWords(link, copy);
  if (link.role !== "packages") return what;
  return link.user === part ? copy.importsFrom(what) : copy.importedBy(what);
}

/** How much a trace reaches, always with what may be missing, or why it reaches nothing. A change that could not be judged says so instead of counting zero. */
export function traceWords(mode: TraceMode, { steps, beside }: Trace, impact: Impact, answers: PartAnswers, copy: SystemPageCopy): string {
  const reached = steps.slice(1).flat().length + beside.length;
  if (mode === "request") return reached ? `${copy.reachCount(reached)} ${copy.stepsMissing}` : copy.traceNone;
  if (reached) return `${copy.impactCount(reached)} ${copy.stepsMissing}`;
  if (impact === "loading") return copy.impactLoading;
  if (impact === "failed") return copy.impactFailed;
  const linked = answers.calledBy.length + answers.calls.length + answers.data.length + answers.outside.length > 0;
  if (!linked) return copy.impactUnknown;
  // Without the server's answer, only the links on the map were followed.
  return impact === "none" ? copy.impactMapOnly : copy.impactNone;
}
