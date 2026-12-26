"use client";

import type { ElementType, ReactNode } from "react";
import { bandForScore, formatScore, HEALTH_BAND_LABEL } from "@repowise-dev/types/health";
import type {
  ModuleHealthDetail as ModuleHealthDetailModel,
  ModuleHealthOwner,
} from "@repowise-dev/types/modules";
import { FileSection } from "../files/file-section";
import { healthBandColor } from "../health/tokens";
import { formatNumber } from "../lib/format";
import { OwnerAvatar } from "../owners/owner-avatar";
import type { BreadcrumbSegment } from "../shared/breadcrumb";
import { EntityHeader, PathIdentity } from "../shared/entity/entity-header";
import { FilePath } from "../shared/file-path";
import { FoldedList } from "../shared/folded-list";
import { PageLede } from "../shared/page-lede";
import { StatRibbon, type RibbonStat } from "../stats/stat-ribbon";
import { moduleScore10 } from "./module-helpers";

export interface ModuleHealthDetailViewProps {
  module: ModuleHealthDetailModel;
  /** For a host whose shell draws no breadcrumb of its own. */
  breadcrumb?: BreadcrumbSegment[];
  LinkComponent?: ElementType | undefined;
  onSelectOwner?: (owner: ModuleHealthOwner) => void;
  onSelectFile?: (filePath: string) => void;
  onSelectDecision?: (decisionId: string) => void;
}

/** Rows each list shows before "Show all". */
const LIST_LIMIT = 5;

/** One module: the same opening as a file page, then its owners, hotspots and decisions. */
export function ModuleHealthDetailView({
  module,
  breadcrumb,
  LinkComponent,
  onSelectOwner,
  onSelectFile,
  onSelectDecision,
}: ModuleHealthDetailViewProps) {
  const score = moduleScore10(module.health_score);
  const band = bandForScore(score);
  const color = healthBandColor(band);

  return (
    <div>
      <header className="flex flex-col gap-6">
        <EntityHeader
          eyebrow="MODULE"
          breadcrumb={breadcrumb}
          identity={<PathIdentity path={module.module_path} />}
          LinkComponent={LinkComponent}
        />
        <PageLede
          label="Module health"
          value={formatScore(score)}
          valueColor={color}
          unit="out of 10"
          band={{ label: HEALTH_BAND_LABEL[band], color }}
          layout="beside"
        >
          <ModuleProse module={module} />
        </PageLede>
        <StatRibbon stats={moduleStats(module)} />
      </header>

      <div className="mt-10 grid items-start gap-x-12 gap-y-10 lg:grid-cols-2">
        <FileSection first title="Owners" description="Who is the main author of its files.">
          {module.owners.length === 0 ? (
            <Empty>No git history names an owner for this module yet.</Empty>
          ) : (
            <FoldedList limit={LIST_LIMIT}>
              {module.owners.map((owner) => (
                <Row
                  key={owner.email ?? owner.name}
                  onClick={onSelectOwner && (() => onSelectOwner(owner))}
                >
                  <OwnerAvatar name={owner.name} email={owner.email} size="sm" />
                  <span className="min-w-0 flex-1 text-[var(--color-text-primary)] group-hover:underline">
                    {owner.name}
                  </span>
                  <span className="shrink-0 tabular-nums text-[var(--color-text-tertiary)]">
                    {`${count(owner.file_count, "file")}, ${share(owner.pct)}`}
                  </span>
                </Row>
              ))}
            </FoldedList>
          )}
        </FileSection>

        <FileSection
          first
          title="Top hotspots"
          description="Complex files that change often, the most active first."
        >
          {module.top_hotspots.length === 0 ? (
            <Empty>No hotspots in this module.</Empty>
          ) : (
            <FoldedList limit={LIST_LIMIT} total={module.hotspot_count}>
              {module.top_hotspots.map((path) => (
                <Row key={path} onClick={onSelectFile && (() => onSelectFile(path))}>
                  <FilePath path={path} mode="full" className="group-hover:underline" />
                </Row>
              ))}
            </FoldedList>
          )}
        </FileSection>

        {module.governing_decisions.length > 0 && (
          <FileSection first title="Governing decisions" className="lg:col-span-2">
            <FoldedList limit={LIST_LIMIT}>
              {module.governing_decisions.map((decision) => {
                // Older backends send bare ids.
                const { id, title, status } =
                  typeof decision === "string"
                    ? { id: decision, title: decision, status: null }
                    : decision;
                return (
                  <Row key={id} onClick={onSelectDecision && (() => onSelectDecision(id))}>
                    <span className="min-w-0 flex-1 text-[var(--color-text-primary)] group-hover:underline">
                      {title}
                    </span>
                    {status && (
                      <span className="shrink-0 text-[var(--color-text-tertiary)]">{status}</span>
                    )}
                  </Row>
                );
              })}
            </FoldedList>
          </FileSection>
        )}
      </div>
    </div>
  );
}

function Empty({ children }: { children: ReactNode }) {
  return <p className="text-xs text-[var(--color-text-tertiary)]">{children}</p>;
}

/** A hairline row: a button where it leads somewhere, plain text where it does not. */
function Row({ onClick, children }: { onClick?: (() => void) | undefined; children: ReactNode }) {
  const layout = "flex w-full min-w-0 items-center gap-3 py-2 text-left text-xs";
  return (
    <li>
      {onClick ? (
        <button
          type="button"
          onClick={onClick}
          className={`group rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] ${layout}`}
        >
          {children}
        </button>
      ) : (
        <div className={layout}>{children}</div>
      )}
    </li>
  );
}

function count(n: number, noun: string): string {
  return `${formatNumber(n)} ${noun}${n === 1 ? "" : "s"}`;
}

/** A 0 to 1 share as a percentage that never rounds a real share to zero. */
function share(ratio: number): string {
  const pct = ratio * 100;
  return pct > 0 && pct < 1 ? "<1%" : `${Math.round(pct)}%`;
}

function ModuleProse({ module: m }: { module: ModuleHealthDetailModel }) {
  return (
    <>
      <p>
        {`${count(m.file_count, "file")} with ${count(m.symbol_count, "symbol")}, from ${count(m.contributor_count, "contributor")}.`}
        {m.primary_owner &&
          ` ${m.primary_owner} is the main author of ${share(m.primary_owner_pct)} of the files${
            m.is_silo ? ", so most of what is known about this module sits with one person" : ""
          }.`}
      </p>
      <p className="mt-3">
        The score weighs ownership, hotspots, churn, unused code and docstrings. It is not the
        average code health of the files.
      </p>
    </>
  );
}

function moduleStats(m: ModuleHealthDetailModel): RibbonStat[] {
  return [
    {
      label: "Hotspots",
      value: formatNumber(m.hotspot_count),
      sub: m.file_count > 0 ? `${share(m.hotspot_count / m.file_count)} of files` : undefined,
    },
    {
      label: "Unused lines",
      value: formatNumber(m.dead_code_lines),
      hint: "Lines in code the index found no use of.",
    },
    {
      label: "Documented",
      value: `${Math.round(m.doc_coverage_pct)}%`,
      sub: "of symbols",
      hint: "Symbols that carry a docstring or a doc comment.",
    },
    {
      label: "Bus factor",
      value: String(m.median_bus_factor),
      sub: `lowest ${m.min_bus_factor}`,
      hint: "How many people would have to leave before nobody knows a file: the median over the module's files.",
    },
    {
      label: "Average churn",
      value: String(Math.round(m.avg_churn_percentile)),
      sub: "percentile",
      hint: "How often its files change compared with the rest of the repository, from 0 to 100.",
    },
  ];
}
