/**
 * Node-kind registry: the word, icon, outline and place on the map of each
 * kind a part can have, from the system graph or the run view. A new kind is
 * one entry here; a kind this build does not know reads as a service.
 */

import { AppWindow, Cog, Database, Globe, ListOrdered, Package, Plug, Search, Server, Split, SquareTerminal, Timer, Zap, type LucideIcon } from "lucide-react";
import type { ShapeName } from "./part-shapes";

/** Where a kind is drawn: with the programs, with the shared code, or in a band of its own. */
export type KindPlace = "program" | "code" | "data" | "outside";

export interface NodeKind {
  label: string;
  icon: LucideIcon;
  shape: ShapeName;
  place: KindPlace;
  /** People or other systems come in through it. */
  front?: true;
}

const SERVICE: NodeKind = { label: "Service", icon: Server, shape: "box", place: "program" };
const WEB: NodeKind = { label: "Web app", icon: AppWindow, shape: "window", place: "program", front: true };
const QUEUE: NodeKind = { label: "Queue or topic", icon: ListOrdered, shape: "pipe", place: "data" };
const OUTSIDE: NodeKind = { label: "Outside system", icon: Globe, shape: "pill", place: "outside" };

export const NODE_KINDS: Readonly<Record<string, NodeKind>> = {
  service: SERVICE,
  app: SERVICE,
  web: WEB,
  frontend: WEB,
  cli: { label: "Command line", icon: SquareTerminal, shape: "box", place: "program" },
  client: { label: "Client", icon: AppWindow, shape: "box", place: "program" },
  gateway: { label: "Gateway", icon: Split, shape: "hexagon", place: "program", front: true },
  worker: { label: "Worker", icon: Cog, shape: "stack", place: "program" },
  job: { label: "Job", icon: Timer, shape: "stack", place: "program" },
  library: { label: "Library", icon: Package, shape: "sheet", place: "code" },
  plugin: { label: "Plugin", icon: Plug, shape: "sheet", place: "code" },
  database: { label: "Database", icon: Database, shape: "drum", place: "data" },
  store: { label: "Data store", icon: Database, shape: "drum", place: "data" },
  cache: { label: "Cache", icon: Zap, shape: "drum", place: "data" },
  search: { label: "Search index", icon: Search, shape: "drum", place: "data" },
  queue: QUEUE,
  topic: QUEUE,
  external: OUTSIDE,
  outside: OUTSIDE,
  unplaced: { ...SERVICE, label: "Not placed" },
};

/** An unknown future kind reads as a service. */
export function nodeKind(kind: string): NodeKind {
  return Object.hasOwn(NODE_KINDS, kind) ? NODE_KINDS[kind]! : SERVICE;
}
