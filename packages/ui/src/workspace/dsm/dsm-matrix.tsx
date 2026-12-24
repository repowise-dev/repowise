"use client";

/**
 * DSM grid — renders a `DsmMatrix` as a services × services table. Rows depend on
 * columns: a filled cell `[row][col]` means the row service depends on the column
 * service, tinted by the dominant edge kind. Rule violations are ringed red,
 * dependency-cycle cells amber. The diagonal is inert (a service vs itself).
 *
 * Pure presentation: the host builds the matrix with `buildDsm` and passes it in.
 * Designed to scale — the cell grid is plain CSS, no per-cell React Flow.
 */

import { useMemo, useState } from "react";
import type { ArchitectureMetrics, DsmCell, DsmMatrix, NodeRole } from "@repowise-dev/types";
import { EmptyState } from "../../shared/empty-state";
import { edgeKindStyle } from "../system-map/edge-kinds";
import { roleStyle } from "../system-map/architecture";

export interface DsmMatrixViewProps {
  matrix: DsmMatrix;
  /**
   * Optional architecture metrics (Phase 6). When present, the header shows the
   * score / propagation cost / core size and the diagonal is tinted by each
   * service's core-periphery role, making the cyclic core block obvious.
   */
  metrics?: ArchitectureMetrics;
  /** Optional click handler for a present cell (drill to the dependency). */
  onSelectCell?: (cell: DsmCell) => void;
}

const CELL = 30;
const HEADER = 150;

/**
 * Max services rendered per axis. The grid is a single flat CSS grid of
 * `(n+1)²` cells — for large `n` that is tens of thousands of DOM nodes. Above
 * this threshold we render only the top-N most-connected services on both axes
 * (a render budget, mirroring the hosted system-map node budget) so the grid is
 * bounded to `(N+1)²` cells. The counts strip still summarises the full matrix.
 */
const DSM_RENDER_BUDGET = 60;

/**
 * Slice `matrix` down to the `DSM_RENDER_BUDGET` most-connected services on both
 * axes when it exceeds the budget. Degree = present cells in a service's row
 * (out-degree) + present cells in its column (in-degree); ties break by original
 * axis order for determinism. The sliced `cells[i][j]` still means
 * selected-service-i depends on selected-service-j, so diagonal detection
 * (`i === j`) and role lookup via the sliced `axis[j]` stay correct.
 */
function budgetMatrix(matrix: DsmMatrix): { matrix: DsmMatrix; total: number } {
  const total = matrix.axis.length;
  if (total <= DSM_RENDER_BUDGET) return { matrix, total };

  const degree = new Array<number>(total).fill(0);
  for (let i = 0; i < total; i += 1) {
    const row = matrix.cells[i] ?? [];
    for (let j = 0; j < total; j += 1) {
      if (row[j]?.present) {
        degree[i] = (degree[i] ?? 0) + 1; // out-degree (row i)
        degree[j] = (degree[j] ?? 0) + 1; // in-degree (column j)
      }
    }
  }

  // Top-N by degree, tie-broken by original axis order (stable index ascending).
  const selected = Array.from({ length: total }, (_, idx) => idx)
    .sort((a, b) => (degree[b] ?? 0) - (degree[a] ?? 0) || a - b)
    .slice(0, DSM_RENDER_BUDGET)
    .sort((a, b) => a - b); // restore original axis order among the kept ones

  const axis = selected.map((idx) => matrix.axis[idx] ?? "");
  const labels = selected.map((idx) => matrix.labels[idx] ?? "");
  const cells = selected.map((i) => selected.map((j) => matrix.cells[i]![j]!));

  return { matrix: { axis, labels, cells }, total };
}

function cellBackground(cell: DsmCell, isDiagonal: boolean, role?: NodeRole): string {
  if (isDiagonal) {
    // The diagonal is a service vs itself — repurpose it to surface the
    // service's architecture role so the on-diagonal core block stands out.
    if (role) return `color-mix(in srgb, ${roleStyle(role).color} 38%, transparent)`;
    return "var(--color-bg-wash)";
  }
  if (!cell.present) return "transparent";
  if (cell.violation) return "color-mix(in srgb, var(--color-risk-high) 28%, transparent)";
  if (cell.cycle) return "color-mix(in srgb, var(--color-warning) 26%, transparent)";
  const color = edgeKindStyle(cell.kind ?? "http").color;
  return `color-mix(in srgb, ${color} 34%, transparent)`;
}

function cellRing(cell: DsmCell): string {
  if (cell.violation) return "inset 0 0 0 2px var(--color-risk-high)";
  if (cell.cycle) return "inset 0 0 0 2px var(--color-warning)";
  return "none";
}

export function DsmMatrixView({ matrix, metrics, onSelectCell }: DsmMatrixViewProps) {
  const [hover, setHover] = useState<{ row: number; col: number } | null>(null);

  const counts = useMemo(() => {
    let present = 0;
    let violations = 0;
    let cycles = 0;
    for (const row of matrix.cells) {
      for (const cell of row) {
        if (cell.present) present += 1;
        if (cell.violation) violations += 1;
        if (cell.cycle) cycles += 1;
      }
    }
    return { present, violations, cycles };
  }, [matrix]);

  const rolesByNodeId = useMemo(() => {
    const m = new Map<string, NodeRole>();
    for (const r of metrics?.roles ?? []) m.set(r.id, r.role);
    return m;
  }, [metrics]);

  // The grid renders from the budgeted matrix; the counts strip above stays on
  // the full matrix (it is a data summary, not a view of what's drawn).
  const { matrix: view, total } = useMemo(() => budgetMatrix(matrix), [matrix]);
  const budgeted = total > view.axis.length;

  if (matrix.axis.length === 0) {
    return (
      <EmptyState
        title="No services to chart"
        description="The dependency-structure matrix appears once the workspace has indexed services with cross-repo relationships."
      />
    );
  }

  const n = view.axis.length;

  return (
    <div>
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          gap: "4px 16px",
          fontSize: 12,
          color: "var(--color-text-tertiary)",
          marginBottom: 10,
        }}
      >
        <span>
          <strong style={{ color: "var(--color-text-secondary)" }}>{total}</strong> services
        </span>
        <span>
          <strong style={{ color: "var(--color-text-secondary)" }}>{counts.present}</strong>{" "}
          dependencies
        </span>
        {budgeted && (
          <span
            title="The matrix is capped for readability and rendering cost; the most-connected services are shown."
            style={{ fontSize: 12, color: "var(--color-text-tertiary)" }}
          >
            showing top {n} of {total} services by connectivity
          </span>
        )}
        {metrics && metrics.score === null && (
          <span title={metrics.evidence?.summary ?? "Too little evidence to score"}>
            score <strong style={{ color: "var(--color-text-secondary)" }}>not determined</strong>
          </span>
        )}
        {metrics && metrics.score !== null && (
          <span title="Deterministic 1-10 architecture score (higher = lower coupling)">
            score <strong style={{ color: "var(--color-text-secondary)" }}>{metrics.score.toFixed(1)}</strong>
            {metrics.evidence?.coverage && <> ({metrics.evidence.coverage})</>}
          </span>
        )}
        {metrics && metrics.propagation_cost_pct !== null && (
          <span title="Share of other services the average service can reach transitively">
            propagation{" "}
            <strong style={{ color: "var(--color-text-secondary)" }}>
              {metrics.propagation_cost_pct.toFixed(1)}%
            </strong>
          </span>
        )}
        {metrics && (metrics.core_size ?? 0) > 0 && (
          <span style={{ color: "var(--color-warning)" }} title="Largest cyclic group of services">
            core {metrics.core_size}
          </span>
        )}
        {counts.violations > 0 && (
          <span style={{ color: "var(--color-risk-high)" }}>{counts.violations} violation(s)</span>
        )}
        {counts.cycles > 0 && (
          <span style={{ color: "var(--color-warning)" }}>{counts.cycles} cycle cell(s)</span>
        )}
      </div>

      <div style={{ overflow: "auto", maxWidth: "100%" }}>
        <div
          role="grid"
          aria-label="Dependency-structure matrix"
          style={{
            display: "grid",
            gridTemplateColumns: `${HEADER}px repeat(${n}, ${CELL}px)`,
            width: "max-content",
            fontSize: 11,
          }}
        >
          {/* Top-left corner + column headers */}
          <div style={{ position: "sticky", left: 0, zIndex: 2, background: "var(--color-bg-canvas)" }} />
          {view.labels.map((label, j) => (
            <div
              key={`col-${view.axis[j]}`}
              title={view.axis[j]}
              style={{
                height: HEADER,
                display: "flex",
                alignItems: "flex-end",
                justifyContent: "center",
                color:
                  hover?.col === j
                    ? "var(--color-text-primary)"
                    : "var(--color-text-tertiary)",
                writingMode: "vertical-rl",
                transform: "rotate(180deg)",
                whiteSpace: "nowrap",
                overflow: "hidden",
                textOverflow: "ellipsis",
                paddingBottom: 4,
              }}
            >
              {label}
            </div>
          ))}

          {/* Rows */}
          {view.cells.map((row, i) => (
            <RowCells
              key={`row-${view.axis[i]}`}
              i={i}
              row={row}
              label={view.labels[i] ?? ""}
              axisId={view.axis[i] ?? ""}
              axis={view.axis}
              rolesByNodeId={rolesByNodeId}
              hover={hover}
              onHover={setHover}
              {...(onSelectCell ? { onSelectCell } : {})}
            />
          ))}
        </div>
      </div>
    </div>
  );
}

function RowCells({
  i,
  row,
  label,
  axisId,
  axis,
  rolesByNodeId,
  hover,
  onHover,
  onSelectCell,
}: {
  i: number;
  row: DsmCell[];
  label: string;
  axisId: string;
  axis: string[];
  rolesByNodeId: ReadonlyMap<string, NodeRole>;
  hover: { row: number; col: number } | null;
  onHover: (h: { row: number; col: number } | null) => void;
  onSelectCell?: (cell: DsmCell) => void;
}) {
  return (
    <>
      <div
        title={axisId}
        style={{
          position: "sticky",
          left: 0,
          zIndex: 1,
          height: CELL,
          display: "flex",
          alignItems: "center",
          paddingRight: 8,
          justifyContent: "flex-end",
          whiteSpace: "nowrap",
          overflow: "hidden",
          textOverflow: "ellipsis",
          background: "var(--color-bg-canvas)",
          color: hover?.row === i ? "var(--color-text-primary)" : "var(--color-text-secondary)",
        }}
      >
        {label}
      </div>
      {row.map((cell, j) => {
        const isDiagonal = i === j;
        const role = isDiagonal ? rolesByNodeId.get(axis[j] ?? "") : undefined;
        const interactive = cell.present && !isDiagonal && Boolean(onSelectCell);
        const title = isDiagonal && role
          ? `${axisId} · ${roleStyle(role).label} — ${roleStyle(role).description}`
          : cell.present
            ? `${cell.from_id} → ${cell.to_id} (${cell.kind ?? ""})${
                cell.violation ? " · violation" : cell.cycle ? " · cycle" : ""
              }`
            : undefined;
        return (
          <div
            key={`cell-${i}-${j}`}
            role="gridcell"
            title={title}
            onMouseEnter={() => onHover({ row: i, col: j })}
            onMouseLeave={() => onHover(null)}
            onClick={interactive ? () => onSelectCell?.(cell) : undefined}
            style={{
              width: CELL,
              height: CELL,
              boxSizing: "border-box",
              border: "1px solid var(--color-border-subtle)",
              background: cellBackground(cell, isDiagonal, role),
              boxShadow: cellRing(cell),
              cursor: interactive ? "pointer" : "default",
              outline:
                hover && (hover.row === i || hover.col === j)
                  ? "1px solid var(--color-border-default)"
                  : "none",
            }}
          />
        );
      })}
    </>
  );
}
