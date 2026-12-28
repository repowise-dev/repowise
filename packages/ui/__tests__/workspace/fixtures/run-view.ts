import type { RunEdge, RunNode, RunView, SystemGraph } from "@repowise-dev/types/workspace";

const says = (repo: string, file: string, line: number | null, text: string) => ({ repo, file, line, says: text });

const node = (id: string, kind: RunNode["kind"], over: Partial<RunNode> = {}): RunNode => ({
  id, kind, name: id, repo: "shop", repos: ["shop"], service_id: `shop::src/${id}`, path: `src/${id}`, basis: "deploy_file", detail: {}, libraries: [],
  evidence: [says("shop", "compose.yaml", 3, `service ${id} builds ./src/${id}`)], evidence_total: 1, root_file: false, ...over,
});
const shared: Partial<RunNode> = { repo: null, service_id: null, path: null };
const edge = (source: string, target: string, kind: RunEdge["kind"], over: Partial<RunEdge> = {}): RunEdge => ({
  id: `${source}-${kind}-${target}`, source, target, kind, protocol: "http", basis: "contract", count: 1, level: "proven", repos: ["shop"],
  evidence: [says("shop", `src/${source}/main.go`, 12, `${source} ${kind} ${target}`)], evidence_total: 1, root_file: false, ...over,
});

/** A small shop with one of everything the run view can hold. */
export const RUN_VIEW: RunView = {
  available: true,
  version: 1,
  generated_at: "2026-01-01T00:00:00+00:00",
  repos: ["shop"],
  services_first: { show: true, why: "3 running units with 2 known connections", running: 3, connections: 2 },
  nodes: [
    node("web", "app", { libraries: ["shop::libs/ui"] }),
    node("orders", "app"),
    node("mailer", "worker"),
    node("seed", "app", { basis: "runnable_code" }),
    node("paid", "topic", { ...shared, basis: "contract" }),
    node("audit", "topic", { ...shared, basis: "contract", unread: true }),
    node("db", "store", { ...shared, basis: "config", detail: { product: "postgres" } }),
    node("cache", "store", { ...shared, basis: "config", detail: { product: "redis" } }),
    node("api.stripe.com", "outside", { ...shared, basis: "config" }),
    node("sidecar", "unplaced", { ...shared, detail: { image: "acme/sidecar:1" } }),
  ],
  edges: [
    edge("web", "orders", "calls", { count: 3 }),
    edge("orders", "api.stripe.com", "calls", { basis: "config", count: 0, level: null, protocol: null }),
    edge("orders", "paid", "publishes", { protocol: "topic" }),
    edge("paid", "mailer", "delivers", { protocol: "topic" }),
    edge("orders", "audit", "publishes", { protocol: "topic" }),
    edge("orders", "db", "writes", { protocol: "data" }),
    edge("db", "orders", "reads", { protocol: "data" }),
    edge("web", "cache", "uses", { basis: "config", count: 0, level: null, protocol: null }),
  ],
  notes: [],
};

/** The system graph of the same shop. */
export const RUN_GRAPH = {
  nodes: ["src/web", "src/orders", "src/mailer", "src/seed", "libs/ui"].map((path) => ({
    id: `shop::${path}`, repo: "shop", service_path: path, name: path.split("/")[1], kind: "service", provider_count: 0, consumer_count: 0,
  })),
  edges: [],
} as unknown as SystemGraph;
