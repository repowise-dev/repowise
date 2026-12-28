/** How a service's core-periphery role is named and tinted, on the dependency matrix. */

import type { NodeRole } from "@repowise-dev/types";

export interface RoleStyle {
  label: string;
  /** A CSS color (variable) for tinting badges, diagonal cells, and dots. */
  color: string;
  /** One-line meaning, for legends and tooltips. */
  description: string;
}

/** Canonical styling for each core-periphery role (the one place it lives). */
export const ROLE_STYLE: Record<NodeRole, RoleStyle> = {
  core: {
    label: "Core",
    color: "var(--color-warning)",
    description: "In the largest cyclic group: the architectural center.",
  },
  shared: {
    label: "Shared",
    color: "var(--color-accent-secondary)",
    description: "Many services depend on it; it depends on few (a utility).",
  },
  control: {
    label: "Control",
    color: "var(--color-accent-primary)",
    description: "It depends on many; few depend on it (an orchestrator).",
  },
  peripheral: {
    label: "Peripheral",
    color: "var(--color-text-tertiary)",
    description: "Lightly coupled in both directions.",
  },
};

export function roleStyle(role: NodeRole): RoleStyle {
  return ROLE_STYLE[role] ?? ROLE_STYLE.peripheral;
}
