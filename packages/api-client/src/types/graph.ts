import type { GitMetadataResponse } from "./git";

// ---------------------------------------------------------------------------
// Graph
// ---------------------------------------------------------------------------

export interface GraphNodeResponse {
  node_id: string;
  node_type: string;
  language: string;
  symbol_count: number;
  pagerank: number;
  betweenness: number;
  community_id: number;
  is_test: boolean;
  is_entry_point: boolean;
  has_doc: boolean;
  // Phase A: cross-link signals (all optional for back-compat)
  is_hotspot?: boolean;
  churn_percentile?: number | null;
  is_dead?: boolean;
  dead_confidence?: number | null;
  has_decision?: boolean;
  primary_owner?: string | null;
}

export interface GraphEdgeResponse {
  source: string;
  target: string;
  imported_names: string[];
  // The server populates this on every edge row and it was simply never
  // mirrored here, so a consumer wanting to tell an `imports` edge from a
  // `co_changes` one had to cast. Optional and nullable, matching the
  // server's own `GraphEdgeResponse`, so an older backend keeps parsing.
  edge_type?: string | null;
}

/**
 * Shared shape for the node/link graph-response envelopes. The concrete
 * responses below differ only in their node type (and a few extra fields),
 * so they extend this generic rather than repeat `nodes`/`links`.
 */
export interface GraphLike<N> {
  nodes: N[];
  links: GraphEdgeResponse[];
}

export interface GraphExportResponse extends GraphLike<GraphNodeResponse> {
  /** Server set this true when the response was capped (PageRank fill +
   *  reserved dead/hot/flow slots). */
  truncated?: boolean;
  /** Every node the cap ranks, third-party packages and import targets included. */
  total_node_count?: number;
  /** Files the index read, repo-wide and in this response: the figures a
   *  "files" label reads. Older servers omit them. */
  total_file_count?: number | null;
  files_in_view?: number | null;
  /** Repo-wide signal totals vs how many nodes are in this response. */
  dead_total?: number | null;
  dead_in_view?: number | null;
  hot_total?: number | null;
  hot_in_view?: number | null;
}

// Community slice (Phase G4 — constellation blossom)
export interface CommunitySliceNodeResponse extends GraphNodeResponse {
  /** True for one-hop neighbor stubs outside the community. */
  is_boundary?: boolean;
}

export interface CommunitySliceResponse
  extends GraphLike<CommunitySliceNodeResponse> {
  community_id: number;
  member_count: number;
  truncated?: boolean;
  hidden_member_count?: number;
}

// Architecture super-node graph (Phase A)
export interface ArchitectureNodeResponse {
  community_id: number;
  label: string;
  cohesion: number;
  conductance?: number | null;
  member_count: number;
  hidden_member_count?: number;
  top_file: string;
  avg_pagerank: number;
  hotspot_count: number;
  dead_count: number;
  has_decision: boolean;
  doc_coverage_pct: number;
  languages: string[];
}

export interface ArchitectureEdgeResponse {
  source: number;
  target: number;
  edge_count: number;
}

export interface PopulationBreakdownResponse {
  total: number;
  visible: number;
  tests?: number;
  examples?: number;
  docs?: number;
  include_tests?: boolean;
  include_examples?: boolean;
  include_docs?: boolean;
}

export interface UnclusteredFilesResponse {
  file_count: number;
  files?: string[];
}

export interface ArchitectureGraphResponse {
  nodes: ArchitectureNodeResponse[];
  edges: ArchitectureEdgeResponse[];
  population?: PopulationBreakdownResponse | null;
  unclustered?: UnclusteredFilesResponse | null;
}

/** Query flags shared by every community endpoint. Omitted = production only. */
export type PopulationParams = {
  include_tests?: boolean;
  include_examples?: boolean;
  include_docs?: boolean;
};

export interface GraphPathResponse {
  path: string[];
  distance: number;
  explanation: string;
  guessed_hops?: number[];
  visual_context?: unknown;
}

export interface ModuleNodeResponse {
  module_id: string;
  file_count: number;
  symbol_count: number;
  avg_pagerank: number;
  doc_coverage_pct: number;
}

export interface ModuleEdgeResponse {
  source: string;
  target: string;
  edge_count: number;
}

export interface ModuleGraphResponse {
  nodes: ModuleNodeResponse[];
  edges: ModuleEdgeResponse[];
}

export interface EgoGraphResponse extends GraphLike<GraphNodeResponse> {
  center_node_id: string;
  center_git_meta: GitMetadataResponse | null;
  inbound_count: number;
  outbound_count: number;
}

export interface NodeSearchResult {
  node_id: string;
  language: string;
  symbol_count: number;
}

export interface DeadCodeGraphNodeResponse {
  node_id: string;
  node_type: string;
  language: string;
  symbol_count: number;
  pagerank: number;
  betweenness: number;
  community_id: number;
  is_test: boolean;
  is_entry_point: boolean;
  has_doc: boolean;
  confidence_group: string;
}

export type DeadCodeGraphResponse = GraphLike<DeadCodeGraphNodeResponse>;

export interface HotFilesNodeResponse {
  node_id: string;
  node_type: string;
  language: string;
  symbol_count: number;
  pagerank: number;
  betweenness: number;
  community_id: number;
  is_test: boolean;
  is_entry_point: boolean;
  has_doc: boolean;
  commit_count: number;
}

export type HotFilesGraphResponse = GraphLike<HotFilesNodeResponse>;

export interface RepoStatsResponse {
  file_count: number;
  symbol_count: number;
  entry_point_count: number;
  doc_coverage_pct: number;
  freshness_score: number;
  dead_export_count: number;
}
