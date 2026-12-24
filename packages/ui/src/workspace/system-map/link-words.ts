/** What a link is, in words: "6 routes", "sends 1 topic", "writes to it". Pure, no React. */

import type { SystemPageCopy } from "./page-copy";
import { folderBeside } from "./system-view";
import type { AnswerRow, LinkFact, NeighbourRow, PartAnswers, SystemLink, SystemPart } from "./system-view";
import type { Impact } from "./use-impact";

/** The routes, topics or tables behind a link, or that only configuration names the other end. */
function factWords(fact: LinkFact, copy: SystemPageCopy): string {
  return fact.count ? copy.count(fact.unit, fact.count, fact.atLeast) : copy.fromConfig;
}

/** Calls before messages and data; a type this list does not know goes last. */
const TYPE_ORDER = ["data", "topic", "socket", "grpc", "http"];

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
  if (part.kind !== "topic") return [];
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
  const what = linkWords(link, copy);
  if (link.role === "messages") return link.provider === part ? copy.publishesTo(what) : copy.readsFrom(what);
  return link.user === part ? copy.usesTables(what) : copy.definesTables(what);
}

/** What a change can affect. An impact that could not be judged says so instead of counting zero. */
export function impactSentence(impact: Impact, answers: PartAnswers, copy: SystemPageCopy): string {
  if (impact === "loading") return copy.impactLoading;
  if (impact === "failed") return copy.impactFailed;
  if (impact === "none") return copy.impactNotRead;
  if (impact.total_impacted > 0) return copy.impactCount(impact.total_impacted);
  if (!impact.undetermined_targets?.length) return copy.impactNone;
  // With links in the other columns, it cannot say that none was found.
  const linked = answers.calledBy.length + answers.calls.length + answers.data.length > 0;
  return linked ? copy.impactNotFollowed : copy.impactUnknown;
}
