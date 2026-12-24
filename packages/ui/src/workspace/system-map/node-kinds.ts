/**
 * Node-kind registry: the display label of each `SystemNode.kind`. A new kind
 * is one entry here plus the union member in `@repowise-dev/types/workspace`.
 */

import type { SystemNode } from "@repowise-dev/types";

const LABELS: Record<SystemNode["kind"], string> = {
  service: "Service",
  frontend: "Frontend",
  worker: "Worker",
  library: "Library",
  external: "External",
};

/** An unknown future kind reads as a service. */
export function nodeKindLabel(kind: string): string {
  return LABELS[kind as SystemNode["kind"]] ?? LABELS.service;
}
