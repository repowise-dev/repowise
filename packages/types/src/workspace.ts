/**
 * Canonical workspace types — multi-repo views (cross-repo summary, shared
 * contracts, co-changes) plus a few shared per-repo aggregates that the
 * workspace UI consumes directly.
 *
 * Canonical source: engine `WorkspaceResponse` and the per-domain rollups
 * (RepoStats, GitSummary). Downstream backends should rename via an adapter
 * to match these field names before passing to UI components.
 */

export interface RepoStats {
  file_count: number;
  symbol_count: number;
  entry_point_count: number;
  doc_coverage_pct: number;
  freshness_score: number;
  dead_export_count: number;
}

export interface WorkspaceCrossRepoSummary {
  co_change_count: number;
  package_dep_count: number;
  package_diagnostic_count?: number;
  package_diagnostics_emitted?: number;
  package_diagnostic_codes?: string[];
  top_connections: Array<{ repos: string[]; edge_count: number }>;
}

export interface WorkspaceContractSummary {
  total_contracts: number;
  total_links: number;
  /** The links whose two ends are in different repositories. Absent from an older server. */
  links_between_repos?: number;
  by_type: Record<string, number>;
}

/**
 * How a cross-repo link was matched. Closed vocabulary owned by
 * `core/workspace/origins.py::LinkStrategy`; the two are edited together.
 * Render via `linkStrategyCopy` (`@repowise-dev/ui/workspace/link-provenance`).
 */
export type LinkStrategy =
  | "exact_id"
  | "pattern_matched"
  | "binding_routed"
  | "shared_table"
  | "service_mapped"
  | "host_only"
  | "gateway_route"
  | "unique_path"
  | "ambiguous_path"
  | "prefix_stripped"
  | "param_segment"
  | "manual"
  | "manifest";

/** A strategy as received: a newer index can stamp a value this build predates. */
export type LinkStrategyWire = LinkStrategy | (string & {});

/**
 * What established a contract. Closed vocabulary owned by
 * `core/workspace/origins.py::ContractOrigin`; the two are edited together.
 * Render via `contractOriginCopy` (`@repowise-dev/ui/workspace/link-provenance`).
 */
export type ContractOrigin =
  | "idl"
  | "package_export"
  | "route_registration"
  | "typed_client"
  | "ddl"
  | "explicit_table"
  | "client_call"
  | "instance_base"
  | "dataflow"
  | "sql_string"
  | "name_heuristic"
  | "name_convention";

/** An origin as received. See `LinkStrategyWire`. */
export type ContractOriginWire = ContractOrigin | (string & {});

export interface WorkspaceContractLinkEntry {
  contract_id: string;
  contract_type: string;
  match_type: string;
  /** The matching rule that made the link (`exact_id`, `binding_routed`, ...); `match_type` derives from it. */
  strategy?: LinkStrategyWire | null;
  confidence: number;
  provider_repo: string;
  provider_file: string;
  provider_symbol: string;
  consumer_repo: string;
  consumer_file: string;
  consumer_symbol: string;
  /**
   * Service boundary the provider sits behind, when the workspace declares one.
   * Matching skips a pair only when the repo *and* the service are the same, so
   * this is what explains a link between two services inside one repo.
   */
  provider_service: string | null;
  /** The same, for the calling side. */
  consumer_service: string | null;
  /**
   * The linked contracts' symbol ids, so a caller can name the code rather than
   * a display label. Null when that side never bound to one.
   */
  provider_symbol_id: string | null;
  consumer_symbol_id: string | null;
  /**
   * The consumer's own contract id when it is not spelled like `contract_id`,
   * which names the provider's (a queue bound to that exchange, or a path
   * matched across case, a wildcard method or a mount prefix); null otherwise.
   */
  consumer_contract_id?: string | null;
  /** The other functions of `consumer_file` that make the same call; `consumer_symbol_id` is the first. */
  more_consumer_symbol_ids?: string[];
  /** The lines of those calls. */
  consumer_lines?: number[];
}

export interface WorkspaceCoChangeEvidence {
  /** Distinct author emails behind the pair (bounded sample). */
  authors: string[];
  /** Example matched commit pairs: short SHAs, date, time gap in hours. */
  commit_pairs: Array<{
    source_sha: string;
    target_sha: string;
    date: string;
    gap_hours: number;
  }>;
  /** Largest time gap between a matched commit pair, in hours. */
  max_gap_hours: number;
}

/**
 * Which way a link between two services runs: `a_to_b` when `a` is the consumer
 * or dependent, `both` for a co-change (it has no direction).
 */
export type ServiceLinkDirection = "a_to_b" | "b_to_a" | "both";

/** What a row between two services is: which of its payload fields is set. */
export type ServiceLinkEvidence = "contract" | "package" | "co_change";

/**
 * One piece of evidence behind an edge between two services, each end resolved
 * to its service the way the system graph was built. Mirrors
 * `repowise.core.workspace.links_between`.
 */
export interface ServiceLinkEntry {
  /** The system-graph edge kind it folds into. */
  kind: SystemEdgeKind | (string & {});
  direction: ServiceLinkDirection;
  evidence: ServiceLinkEvidence;
  /** Set when `evidence` is `contract`: a contract link or service link. */
  link?: WorkspaceContractLinkEntry | null;
  /** What established each end's contract; null when unknown. */
  provider_origin?: ContractOriginWire | null;
  consumer_origin?: ContractOriginWire | null;
  /** The line of each end's HTTP or gRPC contract; null for other kinds, when unrecorded, and when it is or may be on several lines. */
  provider_line?: number | null;
  consumer_line?: number | null;
  /** Set when `evidence` is `package`. */
  package_dep?: WorkspacePackageDepEntry | null;
  /** Set when `evidence` is `co_change`. */
  co_change?: WorkspaceCoChangeEntry | null;
}

export interface ServiceLinksTotal {
  kind: SystemEdgeKind | (string & {});
  direction: ServiceLinkDirection;
  count: number;
}

/** `GET /api/workspace/system-graph/links`: one page of rows between `a` and `b`. */
export interface ServiceLinksBetween {
  a: string;
  b: string;
  /** The graph and the contracts record different repo heads; rows may be missing. */
  stale_graph?: boolean;
  /** Ordered by direction, kind, evidence, then ids and files. */
  links: ServiceLinkEntry[];
  /** Rows matching every filter; the page is cut from these. */
  total: number;
  /**
   * Rows per edge kind and direction, for every kind present, under `q` but not
   * `kind`. Not grouped: a view showing kind families sums them itself.
   */
  totals: ServiceLinksTotal[];
}

export interface WorkspaceCoChangeEntry {
  source_repo: string;
  source_file: string;
  target_repo: string;
  target_file: string;
  strength: number;
  frequency: number;
  last_date: string;
  /** Bounded supporting evidence (#483); null for pre-evidence overlays. */
  evidence: WorkspaceCoChangeEvidence | null;
}

export interface WorkspacePackageDepEntry {
  source_repo: string;
  source_manifest: string;
  target_repo: string;
  target_package: string;
  kind: string;
  /** Maven evidence; absent for path-based ecosystems. */
  target_manifest?: string;
  requested_version?: string | null;
  scope?: string;
  resolution_basis?: string;
}

// ---------------------------------------------------------------------------
// System graph — the service-granular, typed cross-repo structure that the
// Live System Map, blast radius, the DSM, and the MCP/CLI surfaces all read.
// Mirrors `repowise.core.workspace.system_graph` (Python). Edge direction is
// uniform: `source` depends on / calls `target`.
// ---------------------------------------------------------------------------

/** Transport of a system-graph edge. */
export type SystemEdgeKind =
  | "http"
  | "grpc"
  | "socket"
  | "event"
  | "package"
  | "co_change"
  | "db";

/**
 * What an edge kind means at the system level. Mirrors core's
 * `EDGE_KIND_FAMILY` (`repowise.core.workspace.system_graph`), the one owner of
 * kind-to-family; read `SystemEdge.family` rather than mapping kinds here.
 */
export type SystemEdgeFamily = "runtime" | "data" | "build" | "history";

/** How confidently an edge was matched. Behavioral co-change edges are `inferred`. */
export type SystemEdgeMatchType = "exact" | "candidate" | "manual" | "inferred";

/** What a part is. `service` and `store` also stand for "not known more exactly". */
export type PartKind =
  | "service" | "frontend" | "cli" | "gateway" | "worker" | "job" | "library" | "plugin"
  | "database" | "cache" | "search" | "queue" | "store" | "external";

/** A service in the workspace (or a repo-root node when the repo is undivided). */
export interface SystemNode {
  /** Stable id: `"repo"` or `"repo::service/path"`. */
  id: string;
  /** Repo alias — the grouping attribute. */
  repo: string;
  /** Service boundary path, or null for a whole-repo node. */
  service_path: string | null;
  /** Display name (service directory basename, or repo alias). */
  name: string;
  kind: PartKind;
  provider_count: number;
  consumer_count: number;
  contract_types: string[];
  /** Exposes provider contracts no consumer calls. */
  is_orphan_provider: boolean;
  /** Consumes contracts that never matched a provider. */
  is_orphan_consumer: boolean;
  /** Participates in no edges. */
  is_isolated: boolean;
  /**
   * What it provides, by contract type, each contract once. gRPC counts the services
   * it registers, not methods. Absent from a graph an older release wrote.
   */
  provides?: Record<string, number>;
  /** Id of the `ServiceGroup` this service belongs to; absent or null when ungrouped. */
  group?: string | null;
}

/** Where a service group came from: a declared repo tag, a shared alias prefix, or linkage. */
export type ServiceGroupSource = "tag" | "name" | "linked";

/**
 * A group of services the map can draw as one card. Mirrors
 * `repowise.core.workspace.grouping.ServiceGroup`. Core alone decides when to
 * group (`MIN_SERVICES_TO_GROUP`, `MIN_GROUPS`): a non-empty `groups` list is
 * the answer, so a view never re-derives the gate.
 */
export interface ServiceGroup {
  /** `tag:<name>`, `name:<prefix>` or `linked:<smallest member id>`. */
  id: string;
  label: string;
  source: ServiceGroupSource;
  member_count: number;
}

/** A typed, directed relationship between two services (`source` → `target`). */
export interface SystemEdge {
  id: string;
  source: string;
  target: string;
  kind: SystemEdgeKind;
  match_type: SystemEdgeMatchType;
  confidence: number;
  /** Number of underlying contracts / co-changes / deps this edge aggregates. */
  weight: number;
  /** True for contract/package edges, false for behavioral co-change edges. */
  structural: boolean;
  /**
   * Back-pointers to the underlying evidence, for drill-down (bounded). The
   * map's lean view (`?view=map`) sends null on structural edges.
   */
  contract_refs?: string[] | null;
  /** Distinct refs the full edge keeps; set by the lean view in place of the list. */
  ref_count?: number;
  /** The refs are gRPC services as a whole, not methods of one; set by the lean view. */
  whole_services?: boolean;
  /** Strategy of the link that gave the edge its confidence; null on a co-change edge. */
  strategy?: LinkStrategyWire | null;
  /** The kind's family, set by core (an unknown kind is `history`). */
  family?: SystemEdgeFamily | null;
}

export interface SystemGraph {
  version: number;
  generated_at: string;
  nodes: SystemNode[];
  edges: SystemEdge[];
  /** Absent from the map's lean view, which reads `/api/workspace/diagnostics`. */
  diagnostics?: ExtractionDiagnostics;
  /** Service groups; absent or empty when the estate is too small to group. */
  groups?: ServiceGroup[];
  /**
   * Dependencies between the packages inside each repo. They do not feed the score,
   * cycles, dependency rules or blast radius. Absent or empty from an older server.
   */
  declared_packages?: PackageDeclaration[];
}

/**
 * A package whose manifest declares a dependency on another package of its repo.
 * Declared, not seen in use: for npm, shipped code also imports it.
 */
export interface PackageDeclaration {
  repo: string;
  /** Id of the package's node; null when the graph has none for it. */
  source: string | null;
  /** Service id, which a run view part has as its `service_id`. */
  source_service: string;
  source_package: string;
  /** `""` for the repo root. */
  source_folder: string;
  target: string | null;
  target_service: string;
  target_package: string;
  target_folder: string;
  /** The file that declares it. */
  manifest: string;
}

// ---------------------------------------------------------------------------
// Extraction diagnostics — explains the cross-repo link count (providers /
// consumers found, unmatched-by-reason, orphan providers, weak links).
// Mirrors `repowise.core.workspace.diagnostics`.
// ---------------------------------------------------------------------------

/** Why a consumer contract never formed a cross-repo link. */
export type UnmatchedReason =
  | "no_provider"
  | "internal_only"
  | "unlinked"
  | "external_host"
  | "ambiguous_provider";

export interface RepoDiagnostics {
  repo: string;
  providers_by_type: Record<string, number>;
  consumers_by_type: Record<string, number>;
  provider_count: number;
  consumer_count: number;
  /** Contracts by the tier that produced them: `index` or `regex`. */
  providers_by_layer: Record<string, number>;
  consumers_by_layer: Record<string, number>;
  /** Calls that reached a confirmed HTTP wrapper but resolved to no path. */
  http_consumers_unresolved: number;
  /** Broker calls located whose topic or queue name could not be settled. */
  topic_names_unresolved?: number;
}

/** Who uses the function that makes a call with no route; `unknown` when none is proven. */
export type RouteCallerUsage = "unused" | "used" | "tests_only" | "unknown";

/** What is known of an HTTP call that surely has no route in the repo that should serve it. */
export interface MissingRoute {
  repo: string;
  /** The commit that repo's routes were read at. */
  commit: string | null;
  line: number | null;
  /** The function that makes the call. */
  function: string | null;
  usage: RouteCallerUsage;
  /** Files outside tests that use the function. */
  used_in: string[];
}

export interface UnmatchedConsumer {
  repo: string;
  file_path: string;
  contract_id: string;
  contract_type: string;
  reason: UnmatchedReason;
  /** Places in the file that make this same call. */
  sites?: number;
  /** Set only when the call surely has no route; absent, it is only unmatched. */
  missing_route?: MissingRoute | null;
  /** The HTTP path in the letter case the code writes, when the id lost it. */
  path?: string | null;
}

/** Consumers that matched no provider; calls to outside hosts are counted apart. */
export interface UnmatchedCounts {
  total: number;
  /** Per contract type: `http` calls, `data` table reads and so on. */
  by_type: Record<string, number>;
  outside_hosts: number;
}

export interface OrphanProvider {
  repo: string;
  file_path: string;
  contract_id: string;
  contract_type: string;
  /** Other files of the same repo and service declaring the same id. */
  other_files?: string[];
}

export interface ExtractionDiagnostics {
  total_providers: number;
  total_consumers: number;
  total_links: number;
  weak_link_count: number;
  repo_breakdown: RepoDiagnostics[];
  unmatched_consumers: UnmatchedConsumer[];
  unmatched_by_reason: Record<string, number>;
  /** The one count every surface shows; absent on an older artifact read as stored. */
  unmatched_counts?: UnmatchedCounts | null;
  orphan_providers: OrphanProvider[];
  /** Consumers served by their own repo + service, kept out of `unmatched_consumers`. */
  in_service_consumers?: UnmatchedConsumer[];
  /** Workspace-wide rollup of the per-repo `index` / `regex` split. */
  providers_by_layer: Record<string, number>;
  consumers_by_layer: Record<string, number>;
  /** HTTP client calls located but not resolvable to an endpoint. */
  http_consumers_unresolved: number;
  /**
   * Share of client calls that became an HTTP contract, counting one miss per
   * file that calls out through code no dialect reads. `null` when nothing was
   * seen (0/0 is not 100%) or the artifact predates that count.
   */
  http_consumer_coverage: number | null;
  /** HTTP consumers that linked to another service, and their share of the same denominator. */
  http_consumers_linked?: number | null;
  http_link_coverage?: number | null;
  /** Per repo, files with a network-call token and no consumer contract; `null` before the count existed. */
  unrecognised_call_files?: Record<string, number> | null;
  unrecognised_call_file_count?: number | null;
  /** Broker calls located whose topic or queue name could not be settled. */
  topic_names_unresolved?: number;
  /** Per repo, files using a messaging SDK and no topic contract; `null` before the count existed. */
  unrecognised_message_files?: Record<string, number> | null;
  unrecognised_message_file_count?: number | null;
  /** Per repo, routes located whose full path the source does not settle, so left out. */
  http_routes_unresolved?: Record<string, number>;
}

/** One reason a graph's evidence is short of measured. */
export interface GraphEvidenceReason {
  code: string;
  /** The state this reason alone implies. */
  state: "partial" | "insufficient";
  message: string;
  subjects: string[];
}

/**
 * How much evidence the system graph rests on. When `determined` is false a
 * score, cycle verdict or impact set over it is "not determined", never a
 * clean result. Mirror of `core/workspace/graph_evidence.py`.
 */
export interface GraphEvidence {
  state: "measured" | "partial" | "insufficient";
  determined: boolean;
  /** What an architecture score rests on, in words. Shown wherever the score is. */
  coverage?: string;
  /** The reasons as one sentence; empty when measured. */
  summary: string;
  reasons: GraphEvidenceReason[];
  services: number;
  services_covered?: number;
  runtime_edges: number;
  build_edges: number;
  providers: number;
  consumers: number;
}

// ---------------------------------------------------------------------------
// Cross-repo blast radius — reachability over the system graph. "If I change
// this service, what downstream services and repos break?" Mirrors the
// single-repo blast-radius vocabulary (`blast-radius.ts`): impacted items carry
// an impact `score` and a `distance`. Mirrors `repowise.core.workspace.blast_radius`.
// ---------------------------------------------------------------------------

/** A service reachable from the change, with its ranked impact. */
export interface ImpactedNode {
  /** System-graph node id (`"repo"` or `"repo::service/path"`). */
  id: string;
  repo: string;
  name: string;
  kind: PartKind;
  /** Hops from the nearest changed node (1 = a direct dependent). */
  distance: number;
  /** 0-1 ranked impact, with distance decay and behavioral weighting baked in. */
  score: number;
  /** Reachable via an all-structural path (a real dependency, not co-change). */
  structural: boolean;
  /** Distinct edge kinds that carried impact into this node. */
  edge_kinds: SystemEdgeKind[];
}

export interface CrossRepoBlastRadius {
  /** Resolved node ids the traversal started from. */
  targets: string[];
  /** Distinct repos of the targets. */
  target_repos: string[];
  /** Ranked impact set (strongest first), capped server-side. */
  impacted: ImpactedNode[];
  /** Distinct repos in the impact set, excluding the target repos. */
  impacted_repos: string[];
  /** Impacted nodes reachable via a real dependency. */
  structural_count: number;
  /** Impacted nodes reachable only via co-change correlation. */
  behavioral_count: number;
  max_distance: number;
  /** True count before the server-side cap. */
  total_impacted: number;
  /** Target strings that matched no node or repo. */
  unresolved_targets: string[];
  /** Targets no structural edge touches: their empty reach is "not seen". */
  undetermined_targets?: string[];
  evidence?: GraphEvidence | null;
}

// ---------------------------------------------------------------------------
// Contract schema — the optional request/response field shape a contract
// carries when a parser can recover it (proto message fields today; OpenAPI
// when present). Drives schema-level breaking-change detection.
// Mirrors `repowise.core.workspace.contract_schema`.
// ---------------------------------------------------------------------------

/** One field in a request or response shape. `number` is the proto wire tag. */
export interface SchemaField {
  name: string;
  type: string;
  required?: boolean;
  number?: number | null;
  repeated?: boolean;
  nullable?: boolean | null;
  enum_values?: Array<string | number | boolean> | null;
  location?: "path" | "query" | "header" | "cookie" | "body" | null;
  source_pointer?: string | null;
  children?: SchemaField[];
  items?: SchemaField | null;
}

export interface ContractSchemaIssue {
  code: string;
  side: "request" | "response" | "both" | string;
  source_pointer: string;
  detail?: string;
}

export interface ContractSchema {
  /** Which parser produced the shape (`"proto"` / `"openapi"`). */
  source: string;
  request_fields: SchemaField[];
  response_fields: SchemaField[];
  source_version?: string | null;
  comparison_key?: string | null;
  comparison_ready?: boolean;
  request_state?: "complete" | "partial" | "unsupported" | "unresolved" | null;
  response_state?: "complete" | "partial" | "unsupported" | "unresolved" | null;
  request_media_type?: string | null;
  response_media_type?: string | null;
  response_status_code?: string | null;
  issues?: ContractSchemaIssue[];
}

// ---------------------------------------------------------------------------
// Breaking-change guard — provider contract changes that break consumers across
// repos, computed by diffing the current contracts against the previously
// indexed set. Mirrors `repowise.core.workspace.breaking_change`.
// ---------------------------------------------------------------------------

/** How a breaking change ranks. `breaking` = wire-incompatible; `warning` = source risk. */
export type BreakingChangeSeverity = "breaking" | "warning";

/** A consumer exposed to a provider finding through a matched contract link. */
export interface BreakingChangeConsumer {
  repo: string;
  service: string | null;
  /** System-graph node id of the consumer (for map badging). */
  node_id: string;
  /** The exact consumer file that calls the changed contract. */
  file: string;
  symbol: string;
  /** Looked-up id for `symbol`; `null` when the consumer did not resolve to one. */
  symbol_id?: string | null;
  match_type: string;
  confidence: number;
}

export interface BreakingChange {
  /** Rule key: `removed_endpoint` | `removed_field` | `field_type_changed` | ... */
  kind: string;
  severity: BreakingChangeSeverity;
  contract_id: string;
  contract_type: string;
  provider_repo: string;
  provider_file: string;
  provider_symbol: string;
  /** Looked-up id for `provider_symbol`; `null` when it did not resolve to one. */
  provider_symbol_id?: string | null;
  provider_service: string | null;
  /** System-graph node id of the changed provider. */
  provider_node_id: string;
  /** Human-readable one-liner. */
  detail: string;
  /** Request/response side when the finding is side-specific. */
  side?: "request" | "response" | null;
  /** Parser family and fidelity key used for the comparison. */
  comparison_source?: string | null;
  comparison_key?: string | null;
  field_name?: string | null;
  old_value?: string | null;
  new_value?: string | null;
  impacted_consumers: BreakingChangeConsumer[];
}

export interface BreakingChangeReport {
  version: number;
  /**
   * When detection ran, or `null` if it never has. An empty `changes` list
   * means "nothing broke" only when this is set.
   */
  generated_at: string | null;
  changes: BreakingChange[];
  total: number;
  breaking_count: number;
  warning_count: number;
  /** Distinct repos with an endpoint-exposed consumer. */
  impacted_repos: string[];
  /** Distinct system-graph node ids with an endpoint-exposed consumer. */
  impacted_services: string[];
  total_impacted_consumers: number;
}

// ---------------------------------------------------------------------------
// Architecture conformance — declared dependency rules + dependency cycles.
// A team declares allow/deny dependency rules in `.repowise-workspace.yaml`;
// the checker reports structural dependencies that violate them, plus any
// circular service dependencies. Mirrors `repowise.core.workspace.conformance`
// and `repowise.core.workspace.cycles`.
// ---------------------------------------------------------------------------

/**
 * One conformance rule. `source` / `target` are matchers: `"*"` (any service),
 * `"tag:<name>"` (repo tag), or a glob over node id / repo / name. `allow=false`
 * (default) denies the dependency; `allow=true` whitelists an exception.
 */
export interface ConformanceRule {
  source: string;
  target: string;
  allow: boolean;
  description: string;
}

/** A structural dependency that a deny rule forbids. */
export interface ConformanceViolation {
  /** The rule's source matcher that fired. */
  rule_source: string;
  /** The rule's target matcher that fired. */
  rule_target: string;
  rule_description: string;
  /** Offending service node id (depends on `target`). */
  source: string;
  source_name: string;
  /** Service node id depended upon. */
  target: string;
  target_name: string;
  /** The system-graph edge that violates the rule (for map badging). */
  edge_id: string;
  edge_kind: SystemEdgeKind;
  severity: string;
}

/** One elementary circular dependency among services (`nodes[i] -> nodes[i+1]`, wrapping). */
export interface DependencyCycle {
  /** Participating service ids in traversal order. */
  nodes: string[];
  /** System-graph edge ids forming the loop. */
  edge_ids: string[];
  /** Number of services in the cycle. */
  length: number;
  /** Edge kinds on each leg: `leg_kinds[i]` joins `nodes[i]` to the next node. */
  leg_kinds?: string[][];
  /** Legs only an asynchronous (event) edge joins. */
  async_legs?: number;
}

/** A name in a rule that matches no service, so the rule has no effect. */
export interface EmptyRuleMatcher {
  /** The rule, as the CLI prints it. */
  where: string;
  matcher: string;
  /** The one known name it probably stands for. */
  suggestion?: string | null;
}

/** A name in a rule that a service had before it was renamed. */
export interface RenamedRuleMatcher {
  where: string;
  matcher: string;
  /** What those services are called now. */
  suggestion: string;
  /** What the rule covers until the name is written out. */
  covers: "earlier" | "current" | "both" | "neither";
  message: string;
}

export interface ConformanceReport {
  version: number;
  /**
   * When the check ran, or `null` if it never has. Zero violations means
   * "clean" only when this is set — otherwise nothing looked.
   */
  generated_at: string | null;
  /** How many rules were declared and evaluated. */
  rules_evaluated: number;
  violations: ConformanceViolation[];
  cycles: DependencyCycle[];
  violation_count: number;
  /** How many cycles `cycles` lists, after the reporting cap. */
  cycle_count: number;
  /** How many cycles exist. Above `cycle_count` when the list was cut. */
  total_cycles: number;
  /** True when the enumeration budget stopped the count: `total_cycles` is "at least". */
  total_capped?: boolean;
  /** Distinct repos participating in a violation. */
  violating_repos: string[];
  /** False when the graph had too little evidence for "no cycles" to mean anything. */
  cycles_determined?: boolean | null;
  evidence?: GraphEvidence | null;
  /** Of the whole workspace, also when a repo narrows the findings. Null on an older report. */
  empty_matchers?: EmptyRuleMatcher[] | null;
  /** Why a name that matches nothing could not be told from one of a repo not read. */
  matchers_not_checked?: string | null;
  renamed_matchers?: RenamedRuleMatcher[] | null;
  /** What patterns cover since the last update changed service names, one sentence each. */
  pattern_changes?: string[];
}

// ---------------------------------------------------------------------------
// Dependency-structure matrix (DSM) — a dense governance view derived purely
// from the system graph + conformance report (built client-side, no endpoint).
// Services index both axes; a cell is the relationship from the row service to
// the column service.
// ---------------------------------------------------------------------------

/** One DSM cell: the dependency from `from_id` (row) on `to_id` (column). */
export interface DsmCell {
  from_id: string;
  to_id: string;
  /** True when at least one structural edge runs row → column. */
  present: boolean;
  /** The dominant edge kind for the cell, or null when empty. */
  kind: SystemEdgeKind | null;
  /** The cell's edge ids (for drill-down / highlighting). */
  edge_ids: string[];
  /** Row → column dependency violates a declared rule. */
  violation: boolean;
  /** Row → column edge participates in a dependency cycle. */
  cycle: boolean;
}

export interface DsmMatrix {
  /** Service ids in axis order (rows and columns share this order). */
  axis: string[];
  /** Display names parallel to `axis`. */
  labels: string[];
  /** Row-major cells: `cells[i][j]` is the dependency of `axis[i]` on `axis[j]`. */
  cells: DsmCell[][];
}

// ---------------------------------------------------------------------------
// Architecture metrics (Phase 6) — the standard architecture-complexity read
// over the system graph: propagation cost, core-periphery roles, and one
// deterministic 1-10 score. Structural edges only; co-change is excluded.
// Mirror of `core/workspace/architecture_metrics.py`.
// ---------------------------------------------------------------------------

/** A service's core-periphery role. */
export type NodeRole = "core" | "shared" | "control" | "peripheral";

/** Whether the dependency structure is core-periphery or hierarchical. */
export type ArchitectureType = "core-periphery" | "hierarchical" | "undetermined";

/** Per-service architectural role and visibility profile. */
export interface NodeArchitectureRole {
  id: string;
  repo: string;
  name: string;
  /** Services that can reach this one (column sum of the visibility matrix). */
  visibility_fan_in: number;
  /** Services this one can reach (row sum of the visibility matrix). */
  visibility_fan_out: number;
  role: NodeRole;
}

/**
 * The whole-workspace architecture-complexity metrics. Every measured figure
 * is `null` when `evidence` is insufficient: nothing seen is not a 10/10.
 */
export interface ArchitectureMetrics {
  node_count: number;
  /** Count of structural (dependency) edges the metrics were computed over. */
  structural_edge_count: number;
  /** Fraction (0-1) of other services the average service can reach. */
  propagation_cost: number | null;
  /** `propagation_cost` as a percentage, 1 decimal — for display. */
  propagation_cost_pct: number | null;
  /** Size of the largest cyclic group (largest SCC ≥ 2). */
  core_size: number | null;
  /** `core_size / node_count`. */
  core_ratio: number | null;
  /** Service ids in the largest cyclic group. */
  core_members: string[];
  /** Elementary dependency cycles (matches the conformance report's count). */
  cycle_count: number | null;
  /** True when the enumeration budget stopped the count: `cycle_count` is "at least". */
  cycle_count_capped?: boolean;
  /** Declared-rule violations folded into the score (0 when no rules). */
  conformance_violations: number;
  architecture_type: ArchitectureType;
  /** Deterministic 1-10 architecture score (higher = lower coupling). */
  score: number | null;
  /** Count of services per role. */
  role_breakdown: Record<NodeRole, number>;
  roles: NodeArchitectureRole[];
  generated_at: string;
  evidence?: GraphEvidence | null;
}

// ---------------------------------------------------------------------------
// Cross-repo test impact: which consumer tests guard a provider change.
// Mirror of `core/workspace/test_impact.py` and
// `server/schemas/workspace.py::WorkspaceTestImpactResponse`.
// ---------------------------------------------------------------------------

/** How a recommendation was arrived at. */
export type TestImpactBasis = "measured" | "inferred";

/** The state one consumer file ended the join in. */
export type TestImpactState = "measured" | "inferred" | "none" | "unresolved";

/** Why a contract link could not be followed into the consumer's tests. */
export type TestImpactUnresolvedReason =
  | "no_index"
  | "unbound"
  | "symbol_missing"
  | "lookup_failed";

/** A test in a consumer repo that guards a changed provider file. */
export interface WorkspaceTestRecommendation {
  test_id: string;
  test_file: string;
  consumer_repo: string;
  /** Every consumer file that reached this test, sorted. */
  consumer_files: string[];
  /** The symbols the contracts bound to in the consumer, sorted. */
  consumer_symbol_ids: string[];
  provider_repo: string;
  contract_ids: string[];
  contract_types: string[];
  basis: TestImpactBasis;
  /** "coverage-map" | "call-graph" | "import-graph". */
  via: string;
  /** The link's confidence as a plain number, not a percentage. */
  confidence: number;
  /** Provider files this test guards. */
  source_files: string[];
  evidence: Record<string, unknown>[];
}

/** A contract link the join could not follow, and why. */
export interface WorkspaceUnresolvedLink {
  consumer_repo: string;
  consumer_file: string;
  consumer_symbol_id: string | null;
  provider_repo: string;
  provider_file: string;
  contract_id: string;
  contract_type: string;
  reason: TestImpactUnresolvedReason | string;
  detail: string | null;
}

/** One consumer file the join looked at, and the state it ended in. */
export interface WorkspaceTestImpactFile {
  consumer_repo: string;
  consumer_file: string;
  state: TestImpactState;
  measured_tests_count: number;
  inferred_tests_count: number;
  /** The tier that answered, or null when nothing did. */
  via: string | null;
  provider_repos: string[];
  contract_ids: string[];
  consumer_symbol_ids: string[];
}

/** `GET /api/workspace/test-impact`: consumer tests for a provider change. */
export interface WorkspaceTestImpactResponse {
  workspace: boolean;
  recommendations: WorkspaceTestRecommendation[];
  recommendations_total: number;
  recommendations_emitted: number;
  recommendations_truncated: boolean;
  recommendations_omitted: number;
  recommendations_by_basis: Record<string, number>;
  recommendations_by_repo: Record<string, number>;
  recommendations_by_consumer_repo: Record<string, number>;
  unresolved: WorkspaceUnresolvedLink[];
  files_analyzed: WorkspaceTestImpactFile[];
  /**
   * Counters plus, when the answer is empty, the `reason` that produced it
   * ("no_contract_data" | "no_changed_files" | "no_matching_links" |
   * "no_contract_links" | "no_contract_store" | "lookup_failed"), and for "lookup_failed" a
   * `detail` naming what failed.
   */
  summary: Record<string, unknown>;
}

/** What the deploy files start and what it talks to, for a workspace or one repository. */
export type {
  RunViewEdge as RunEdge,
  RunViewEvidence as RunEvidence,
  RunViewNode as RunNode,
  RunViewResponse as RunView,
} from "./generated/http.js";
