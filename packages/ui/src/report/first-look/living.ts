import type {
  FirstLookLivingItem,
  FirstLookLivingReport,
  FirstLookItemStatus,
} from "@repowise-dev/types/first-look";
import { formatNumber } from "../../lib/format";

export type LivingSection = FirstLookLivingReport["sections"][number];

/** Statuses a person or an agent set that close an item. */
const CLOSED: ReadonlySet<FirstLookItemStatus> = new Set(["done", "resolved", "false_positive"]);

export const isClosed = (item: FirstLookLivingItem): boolean => CLOSED.has(item.status);

/** How far the repository has come since the first look, for the progress line. */
export interface Progress {
  resolved: number;
  acknowledged: number;
  added: number;
  /** Every item the bar is a share of: what is open now plus what was resolved. */
  total: number;
}

export function progress(report: FirstLookLivingReport): Progress {
  const items = report.sections.flatMap((s) => s.items);
  const resolved = (report.baseline?.resolved.length ?? 0) + items.filter(isClosed).length;
  return {
    resolved,
    acknowledged: items.filter((i) => i.status === "acknowledged").length,
    added: items.filter((i) => i.change === "new").length,
    total: items.length + (report.baseline?.resolved.length ?? 0),
  };
}

/** The strip's number for a section: what the section counts, with its unit where it is a share. */
export function stripValue(
  section: LivingSection,
  countOf: (n: string, total: string) => string,
): string {
  const facts = section.facts;
  if (section.key === "tests" && typeof facts.line_pct === "number") return `${Math.round(facts.line_pct)}%`;
  // Dead code and health quote the counts every other surface quotes: the
  // deletion-ready count and Fix first's due items. A report written before
  // those facts existed falls through to its item count.
  if (section.key === "dead_code" && typeof facts.safe === "number") return formatNumber(facts.safe);
  if (section.key === "health" && typeof facts.due === "number") return formatNumber(facts.due);
  if (section.key === "security") {
    const open = section.items.filter((i) => !isClosed(i));
    return formatNumber(open.reduce((n, i) => n + Math.max(i.locations_total, 1), 0));
  }
  if (section.key === "ownership") {
    const posture = ownershipPosture(section);
    if (posture) return countOf(formatNumber(posture.single), formatNumber(posture.components));
  }
  return formatNumber(section.items.length);
}

/** Components resting on one person, of all counted: a standing condition, not a task. */
export function ownershipPosture(section: LivingSection | undefined): { single: number; components: number } | null {
  const facts = section?.items[0]?.title_facts;
  const single = typeof facts?.bus_factor_1 === "number" ? facts.bus_factor_1 : null;
  const components = typeof facts?.components === "number" ? facts.components : null;
  return single != null && components ? { single, components } : null;
}

/** How a section lays out: most are a list; a few read better as a compact table. */
export type SectionLayout = "list" | "functions" | "dead_code" | "documents" | "coverage";

export function sectionLayout(key: string): SectionLayout {
  switch (key) {
    case "health":
      return "functions";
    case "dead_code":
      return "dead_code";
    case "docs":
      return "documents";
    case "tests":
      return "coverage";
    default:
      return "list";
  }
}

/** The narrow column on a wide screen: short lists and standing facts. The tables keep the wide one. */
export const ASIDE: ReadonlySet<string> = new Set(["tests", "docs", "decisions", "hygiene", "ownership"]);

/** A number from an item's facts, or null when core did not record one. */
export function factNumber(item: FirstLookLivingItem, key: string): number | null {
  const v = item.title_facts[key];
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

/** The status word an item shows, if any: new beats open, and open shows nothing. */
export function statusOf(item: FirstLookLivingItem): FirstLookItemStatus | "new" | null {
  if (item.status !== "open") return item.status;
  return item.change === "new" ? "new" : null;
}

/** The baseline items gone since the first look, by the section they sat in. */
export function resolvedBySection(report: FirstLookLivingReport): Map<string, FirstLookLivingItem[]> {
  const out = new Map<string, FirstLookLivingItem[]>();
  for (const item of report.baseline?.resolved ?? []) {
    const list = out.get(item.section) ?? [];
    list.push(item);
    out.set(item.section, list);
  }
  return out;
}

/** The report's "Start here" items, in its order: `report.top`, which core picks from open items. */
export function startHereItems(report: FirstLookLivingReport): FirstLookLivingItem[] {
  const byId = new Map(report.sections.flatMap((s) => s.items).map((i) => [i.id, i]));
  return report.top.map((id) => byId.get(id)).filter((i): i is FirstLookLivingItem => i != null);
}
