/**
 * Edge-kind registry: how each `SystemEdgeKind` is labelled and
 * coloured, and which family it belongs to. A new transport is one entry here
 * plus the union member in `@repowise-dev/types/workspace`.
 */

import type { SystemEdgeFamily, SystemEdgeKind } from "@repowise-dev/types";

/**
 * The family of an edge kind. Core sends it on each edge; the registry's
 * `family` answers only for payloads written before that.
 */
export type EdgeFamily = SystemEdgeFamily;

export interface SystemEdgeKindStyle {
  kind: SystemEdgeKind;
  /** Short human label for a legend or a row. */
  label: string;
  /** Semantic tint (a theme CSS var) — carried by the chip glyph. */
  color: string;
  family: EdgeFamily;
}

/** Colours reference theme variables the architecture and knowledge-graph views share. */
export const SYSTEM_EDGE_KINDS: Record<SystemEdgeKind, SystemEdgeKindStyle> = {
  http: { kind: "http", label: "HTTP", color: "var(--color-accent-secondary)", family: "runtime" },
  grpc: { kind: "grpc", label: "gRPC", color: "var(--color-accent-fill)", family: "runtime" },
  socket: { kind: "socket", label: "Socket", color: "var(--color-info)", family: "runtime" },
  event: { kind: "event", label: "Event", color: "var(--color-warning)", family: "runtime" },
  package: { kind: "package", label: "Package", color: "var(--color-accent-primary)", family: "build" },
  db: { kind: "db", label: "Database", color: "var(--color-text-tertiary)", family: "data" },
  co_change: { kind: "co_change", label: "Co-change", color: "var(--color-edge-co-change)", family: "history" },
};

const FALLBACK_KIND: SystemEdgeKindStyle = {
  kind: "http",
  label: "Link",
  color: "var(--color-text-tertiary)",
  // Matches core: a kind it does not know is History, so it is not drawn.
  family: "history",
};

/** Resolve the style for an edge kind, tolerant of an unknown future kind. */
export function edgeKindStyle(kind: string): SystemEdgeKindStyle {
  return SYSTEM_EDGE_KINDS[kind as SystemEdgeKind] ?? FALLBACK_KIND;
}

/** Every edge kind in display order, co-change last. */
export const EDGE_KIND_ORDER: SystemEdgeKind[] = ["http", "grpc", "socket", "event", "package", "db", "co_change"];
