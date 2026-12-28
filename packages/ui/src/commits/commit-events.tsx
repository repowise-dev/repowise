import type { CloudEvent } from "@repowise-dev/types/events";
import { SeverityMark } from "../health/severity-mark";
import type { Severity } from "../health/tokens";
import { MICRO } from "../health/tokens";
import { SlashBreaks } from "../shared/file-path";
import { FoldedList } from "../shared/folded-list";

/** What each event kind means, in English. A host passes its own words through `labels`. */
export const COMMIT_EVENT_KIND_LABEL: Record<string, string> = {
  ownership_shift: "Declared owner changed",
  owner_inactive: "Main owners stopped changing it",
  bus_factor_drop: "Bus factor fell",
  new_hotspot: "Files became hotspots",
  contract_added: "Provided contract appeared",
  contract_broken: "Contract with consumers disappeared",
  decision_stale: "Governing decision went stale",
  dead_code_growth: "Dead-code findings grew",
  test_reach_drop: "Test reach fell",
  security_finding_introduced: "High security finding appeared",
  health_regression: "Health regressed",
  new_error_group: "New production error group",
};

const SEVERITIES: readonly Severity[] = ["critical", "high", "medium", "low"];

export interface CommitEventsLabels {
  title: string;
  description: string;
  /** The component column when an event names neither a component nor a file. */
  repository: string;
  kind: (kind: string) => string;
  severity: (severity: Severity) => string;
}

const DEFAULT_LABELS: CommitEventsLabels = {
  title: "Flagged when this commit was indexed",
  description: "What the index run at this commit found had moved since the run before it.",
  repository: "Whole repository",
  kind: (k) => COMMIT_EVENT_KIND_LABEL[k] ?? k,
  severity: (s) => s,
};

function field(event: CloudEvent, key: string): string {
  const value = (event.data as Record<string, unknown>)[key];
  return typeof value === "string" ? value : "";
}

/** The file a file-level event (a security finding, a health regression) names. */
function evidenceFile(event: CloudEvent): string {
  const evidence = (event.data as Record<string, unknown>)["evidence"];
  const file = evidence && typeof evidence === "object" ? (evidence as Record<string, unknown>)["file"] : undefined;
  return typeof file === "string" ? file : "";
}

/**
 * The events detected at one commit, for the commit drawer. The host fetches
 * them (already narrowed to the important ones) and passes them in; nothing
 * renders when there are none, so a quiet commit carries no empty section.
 */
export function CommitEvents({
  events,
  labels,
}: {
  events: CloudEvent[];
  labels?: Partial<CommitEventsLabels> | undefined;
}) {
  if (events.length === 0) return null;
  const l = { ...DEFAULT_LABELS, ...labels };
  return (
    <section className="space-y-2 border-t border-[var(--color-border-default)] pt-4">
      <div className="space-y-0.5">
        <p className={MICRO}>{l.title}</p>
        <p className="text-xs text-[var(--color-text-tertiary)]">{l.description}</p>
      </div>
      <FoldedList className="text-xs">
        {events.map((e) => {
          const kind = field(e, "repowise.kind");
          const severity = field(e, "repowise.severity");
          const where = field(e, "repowise.component") || evidenceFile(e);
          return (
            <li key={e.id} className="flex items-baseline gap-3 py-1.5">
              <span className="w-16 shrink-0">
                {(SEVERITIES as readonly string[]).includes(severity) && (
                  <SeverityMark severity={severity as Severity} label={l.severity(severity as Severity)} />
                )}
              </span>
              <span className="min-w-0 flex-1">
                <span className="mr-3 text-[var(--color-text-primary)]">{l.kind(kind)}</span>
                <span className={where ? "font-mono text-[var(--color-text-secondary)] [overflow-wrap:break-word]" : "text-[var(--color-text-tertiary)]"}>
                  {where ? <SlashBreaks text={where} /> : l.repository}
                </span>
              </span>
            </li>
          );
        })}
      </FoldedList>
    </section>
  );
}
