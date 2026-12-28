/**
 * Shared types for the refactoring surface.
 *
 * These mirror the `/api/repos/{id}/refactoring/*` responses. The `plan`,
 * `evidence`, and `blast_radius` payloads are open per-type dicts (the backend
 * stores them as JSON); the typed accessors below describe each refactoring
 * type's shape so the plan renderer can read them without `any`.
 */

import type {
  ExtractCallSite,
  ExtractHelperReuse,
  ExtractSlot,
  GeneratedCode,
  RefactoringPlan,
  RefactoringType,
} from "@repowise-dev/types/refactoring";
import { formatNumber } from "../lib/format";

export type {
  Confidence,
  EffortBucket,
  GeneratedCode,
  GeneratedSpan,
  RecommendationValidation,
  RecommendationValidationTarget,
  RefactoringPlan,
  RefactoringSummary,
  RefactoringTargets,
  RefactoringType,
  RefactoringTypeCount,
  ValidationBasis,
  ValidationVia,
} from "@repowise-dev/types/refactoring";

// ── Per-type plan shapes (the open `plan` dict, read defensively) ──────────

export interface ExtractClassGroup {
  name: string | null;
  methods: string[];
  fields: string[];
}

export interface ExtractHelperOccurrence {
  file: string;
  line_start: number;
  line_end: number;
}

export interface CutEdge {
  from: string;
  to: string;
  /** What the edge imports, when that is a short list; else empty. */
  names: string[];
}

export function extractClassGroups(plan: RefactoringPlan): ExtractClassGroup[] {
  const groups = plan.plan?.groups;
  if (!Array.isArray(groups)) return [];
  return groups.map((g) => {
    const rec = (g ?? {}) as Record<string, unknown>;
    return {
      name: typeof rec.name === "string" ? rec.name : null,
      methods: Array.isArray(rec.methods) ? (rec.methods as string[]) : [],
      fields: Array.isArray(rec.fields) ? (rec.fields as string[]) : [],
    };
  });
}

export function extractHelperOccurrences(plan: RefactoringPlan): ExtractHelperOccurrence[] {
  const occ = plan.plan?.occurrences;
  if (!Array.isArray(occ)) return [];
  return occ.map((o) => {
    const rec = (o ?? {}) as Record<string, unknown>;
    return {
      file: String(rec.file ?? ""),
      line_start: Number(rec.line_start ?? 0),
      line_end: Number(rec.line_end ?? 0),
    };
  });
}

/** The existing function an Extract Helper plan calls instead of a new
 *  helper, and what happens at each other site; `null` when the plan adds a
 *  new helper. Sites with an unknown action are dropped. */
export function extractHelperReuse(plan: RefactoringPlan): ExtractHelperReuse | null {
  const r = plan.plan?.reuse as Record<string, unknown> | undefined;
  if (!r || typeof r.existing_symbol !== "string" || !Array.isArray(r.sites)) return null;
  const span = (v: unknown) => {
    const s = (v ?? {}) as Record<string, unknown>;
    return { start: Number(s.start ?? 0), end: Number(s.end ?? 0) };
  };
  const sites = r.sites.flatMap((raw): ExtractHelperReuse["sites"] => {
    const s = (raw ?? {}) as Record<string, unknown>;
    if (s.action !== "replace_with_call" && s.action !== "delete") return [];
    return [
      {
        file: String(s.file ?? ""),
        span: span(s.span),
        action: s.action,
        new_text: typeof s.new_text === "string" ? s.new_text : null,
        replaces: typeof s.replaces === "string" ? s.replaces : null,
      },
    ];
  });
  return {
    existing_symbol: r.existing_symbol,
    file: String(r.file ?? ""),
    span: span(r.span),
    reason: typeof r.reason === "string" ? r.reason : "",
    sites,
  };
}

/** Where the shared helper should live — a directory.
 *
 *  `directory` is the only namespace a plan carries. Plans stored before that
 *  also carried `module`, a graph community label that named a directory the
 *  occurrences did not live in, so it is read last and only as a salvage for an
 *  old row with no `directory`. */
export function helperSite(plan: RefactoringPlan): string | null {
  const site = plan.plan?.suggested_site as Record<string, unknown> | undefined;
  if (!site) return null;
  const dir = typeof site.directory === "string" ? site.directory : null;
  const legacyModule = typeof site.module === "string" ? site.module : null;
  return dir ?? legacyModule;
}

export interface ExtractHelperDetail {
  /** The duplicated block's source (the anchor site, identical across sites),
   *  or `null` when the backend could not read it. */
  snippet: string | null;
  /** 1-indexed line the snippet starts on, for the gutter. */
  snippetStartLine: number | null;
  /** Whether the block was clipped at the size cap. */
  snippetTruncated: boolean;
  /** A deterministic starting name for the helper, e.g. `foo_helper`. */
  suggestedName: string | null;
}

/** The block-level detail added to an extract-helper plan: the snippet itself,
 *  a starting name, and whether it was clipped. Read defensively; every field
 *  degrades to a null/false absence rather than throwing. */
export function extractHelperDetail(plan: RefactoringPlan): ExtractHelperDetail {
  const p = (plan.plan ?? {}) as Record<string, unknown>;
  const snippet = typeof p.snippet === "string" && p.snippet.length > 0 ? p.snippet : null;
  const start = Number(p.snippet_start_line ?? 0);
  return {
    snippet,
    snippetStartLine: snippet && start > 0 ? start : null,
    snippetTruncated: p.snippet_truncated === true,
    suggestedName: typeof p.suggested_name === "string" && p.suggested_name.length > 0
      ? p.suggested_name
      : null,
  };
}

export interface MoveTarget {
  method: string;
  from_class: string;
  to_class: string;
  to_file: string | null;
}

export function moveTarget(plan: RefactoringPlan): MoveTarget | null {
  const p = plan.plan as Record<string, unknown>;
  if (!p || typeof p.method !== "string") return null;
  return {
    method: p.method,
    from_class: String(p.from_class ?? ""),
    to_class: String(p.to_class ?? ""),
    to_file: typeof p.to_file === "string" ? p.to_file : null,
  };
}

export function cycleMembers(plan: RefactoringPlan): string[] {
  const cycle = plan.plan?.cycle;
  return Array.isArray(cycle) ? (cycle as string[]) : [];
}

export function cutEdges(plan: RefactoringPlan): CutEdge[] {
  return readEdges(plan.plan?.cut_edges);
}

/** The other single edges that open the cycle as cheaply as the one named. */
export function equalCuts(plan: RefactoringPlan): CutEdge[] {
  return readEdges(plan.plan?.equal_cuts);
}

/** True when the cycle stays inside one folder, or a folder and its sub-folder. */
export function isInsideFolder(plan: RefactoringPlan): boolean {
  return plan.plan?.inside_folder === true;
}

function readEdges(edges: unknown): CutEdge[] {
  if (!Array.isArray(edges)) return [];
  return edges.map((e) => {
    const rec = (e ?? {}) as Record<string, unknown>;
    return {
      from: String(rec.from ?? ""),
      to: String(rec.to ?? ""),
      names: Array.isArray(rec.names) ? rec.names.map(String) : [],
    };
  });
}

export interface ExtractMethodPlan {
  /** The line span (1-indexed, inclusive) to lift into a helper. */
  span: { start: number; end: number } | null;
  /** Inferred IN parameters and OUT return(s). */
  params: string[];
  returns: string[];
  suggested_name: string | null;
  /** The span awaits: the helper is async and its call site awaited. */
  needs_async: boolean;
  /** For an awaiting span: false when the enclosing function is not async, so
   *  the step is a judgment call. Null when the plan does not say. */
  async_host: boolean | null;
  /** The helper is a method sharing the span's receiver, or a plain function.
   *  Null when the language cannot tell or the plan predates the field. */
  kind: "method" | "function" | null;
  /** Whether the span uses the helper's object; null when it may, through a
   *  bare field name (Java, C++), or the plan does not say. */
  uses_receiver: boolean | null;
  /** Receiver fields the span assigns directly (not through an alias, a
   *  mutating call or delete). Null when not all are known. */
  assigns: string[] | null;
  /** Why the helper cannot share the receiver as it is (a judgment call). */
  receiver_hazard: "receiver_unbound" | "receiver_copy_written" | null;
  /** Typed parameters and outputs; empty for a plan stored before them. */
  typed_params: ExtractSlot[];
  typed_returns: ExtractSlot[];
  /** The helper's header in the file's language, and the statement replacing
   *  the span. Null when the helper's form is unknown or the plan predates it.
   *  `<name>` / `<type>` are placeholders to fill. */
  signature_text: string | null;
  /** The helper's last line handing its outputs back; null without outputs
   *  or on a plan stored before it. */
  return_text: string | null;
  call_site: ExtractCallSite | null;
  /** What the texts cannot say (a value that may move, a call the host
   *  cannot await). */
  notes: string[];
}

const RECEIVER_HAZARDS = ["receiver_unbound", "receiver_copy_written"] as const;

export function extractMethodPlan(plan: RefactoringPlan): ExtractMethodPlan {
  const p = (plan.plan ?? {}) as Record<string, unknown>;
  const sym = (p.new_symbol ?? {}) as Record<string, unknown>;
  const rawSpan = p.span as Record<string, unknown> | undefined;
  const span =
    rawSpan && typeof rawSpan === "object"
      ? { start: Number(rawSpan.start ?? 0), end: Number(rawSpan.end ?? 0) }
      : null;
  return {
    span: span && span.start && span.end ? span : null,
    params: Array.isArray(p.params) ? (p.params as string[]) : [],
    returns: Array.isArray(p.returns) ? (p.returns as string[]) : [],
    suggested_name: typeof p.suggested_name === "string" ? p.suggested_name : null,
    needs_async: p.needs_async === true,
    async_host: typeof p.async_host === "boolean" ? p.async_host : null,
    kind: sym.kind === "method" || sym.kind === "function" ? sym.kind : null,
    uses_receiver: typeof sym.uses_receiver === "boolean" ? sym.uses_receiver : null,
    assigns: Array.isArray(sym.assigns) ? (sym.assigns as string[]) : null,
    receiver_hazard: RECEIVER_HAZARDS.find((h) => h === p.receiver_hazard) ?? null,
    typed_params: Array.isArray(sym.params) ? (sym.params as ExtractSlot[]) : [],
    typed_returns: Array.isArray(sym.returns) ? (sym.returns as ExtractSlot[]) : [],
    signature_text: typeof sym.signature_text === "string" ? sym.signature_text : null,
    return_text: typeof sym.return_text === "string" ? sym.return_text : null,
    call_site: callSite(p.call_site),
    notes: Array.isArray(sym.notes) ? (sym.notes as string[]) : [],
  };
}

function callSite(raw: unknown): ExtractCallSite | null {
  const rec = (raw ?? null) as Record<string, unknown> | null;
  return rec && typeof rec.new_text === "string" && rec.replace_span && typeof rec.replace_span === "object"
    ? (rec as unknown as ExtractCallSite)
    : null;
}

/** The placeholders a plan's texts use for a name or type the code does not
 *  give. Mirror ``refactoring.render.NAME_PLACEHOLDER`` / ``TYPE_PLACEHOLDER``. */
export const HELPER_NAME_PLACEHOLDER = "<name>";
export const HELPER_TYPE_PLACEHOLDER = "<type>";

/** A typed slot as `name: type`, or the bare name when the type is unknown. */
export function slotLabel(slot: ExtractSlot): string {
  return slot.type ? `${slot.name}: ${slot.type}` : slot.name;
}

/** One helper of a staged Extract Method plan, in the order the function
 *  calls them. `name` is null when nothing in the code anchors one. */
export interface ExtractStage {
  name: string | null;
  span: { start: number; end: number };
  ccn: number | null;
  signature_text: string | null;
  call_text: string | null;
  return_text: string | null;
  notes: string[];
}

/** The object carrying the values the stages share, declared once. */
export interface ExtractParameterObject {
  name: string;
  declaration_text: string | null;
  construct_text: string;
  construct_before: number | null;
}

/** A positive whole line number: not a numeric string, a boolean or a float. */
function isLine(v: unknown): v is number {
  return typeof v === "number" && Number.isInteger(v) && v > 0;
}

/** A staged plan's helpers (`plan.stages`) with valid line bounds; empty for
 *  a single-span plan. */
export function extractMethodStages(plan: RefactoringPlan): ExtractStage[] {
  const raw = ((plan.plan ?? {}) as Record<string, unknown>).stages;
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((entry): ExtractStage[] => {
    const s = (entry ?? {}) as Record<string, unknown>;
    const span = (s.span ?? {}) as Record<string, unknown>;
    const start = span.start;
    const end = span.end;
    if (!isLine(start) || !isLine(end)) return [];
    const sym = (s.new_symbol ?? {}) as Record<string, unknown>;
    const site = callSite(s.call_site);
    return [
      {
        name: typeof s.suggested_name === "string" ? s.suggested_name : null,
        span: { start, end },
        ccn: typeof s.ccn === "number" ? s.ccn : null,
        signature_text: typeof sym.signature_text === "string" ? sym.signature_text : null,
        call_text: site ? site.new_text : null,
        return_text: typeof sym.return_text === "string" ? sym.return_text : null,
        notes: Array.isArray(sym.notes) ? (sym.notes as string[]) : [],
      },
    ];
  });
}

/** A staged plan's shared parameter object, or null without one. */
export function extractParameterObject(plan: RefactoringPlan): ExtractParameterObject | null {
  const raw = ((plan.plan ?? {}) as Record<string, unknown>).parameter_object as
    | Record<string, unknown>
    | null
    | undefined;
  if (!raw || typeof raw !== "object" || typeof raw.construct_text !== "string") return null;
  return {
    name: typeof raw.name === "string" ? raw.name : HELPER_NAME_PLACEHOLDER,
    declaration_text: typeof raw.declaration_text === "string" ? raw.declaration_text : null,
    construct_text: raw.construct_text,
    construct_before: typeof raw.construct_before === "number" ? raw.construct_before : null,
  };
}

/** The function's cyclomatic complexity before and after a staged split. */
export function extractOrchestrator(plan: RefactoringPlan): { before: number; after: number } | null {
  const raw = ((plan.plan ?? {}) as Record<string, unknown>).orchestrator as
    | Record<string, unknown>
    | undefined;
  if (!raw || typeof raw.ccn_before !== "number" || typeof raw.ccn_after !== "number") return null;
  return { before: raw.ccn_before, after: raw.ccn_after };
}

/** Line spans as every staged surface prints them: `10–30, 34–60`. */
export function formatSpans(spans: ReadonlyArray<{ start: number; end: number }>): string {
  return spans.map((sp) => `${sp.start}–${sp.end}`).join(", ");
}

/** The lines a staged plan lifts, as the CLI reports them (`evidence.slice_nloc`).
 *  Null for a single-span plan or when the figure was not stored, so no surface
 *  prints a sum of spans as if it were that number. */
export function stagedLineCount(plan: RefactoringPlan): number | null {
  if (extractMethodStages(plan).length < 2) return null;
  const n = Number(plan.evidence?.slice_nloc ?? 0);
  return n > 0 ? n : null;
}

/** The helper an extraction proposes, as one line: `async name(a, b) -> c`.
 *  For a plan stored before the server rendered `signature_text`. */
export function extractMethodSignature(em: ExtractMethodPlan): string {
  const name = em.suggested_name ?? HELPER_NAME_PLACEHOLDER;
  const returns = em.returns.length ? ` -> ${em.returns.join(", ")}` : "";
  return `${em.needs_async ? "async " : ""}${name}(${em.params.join(", ")})${returns}`;
}

/**
 * The lines "Show the code" reads for a step: an extraction's stored slice,
 * otherwise the step's own span. A step's span is the whole function it
 * changes, which for an extraction is far more than the lines that move.
 */
export function stepExcerptRange(
  step: { line_start: number | null; line_end: number | null },
  plan: RefactoringPlan | undefined,
): { start: number; end: number; extraction: ExtractMethodPlan | null; stages: ExtractStage[] } | null {
  const isExtract = plan?.refactoring_type === "extract_method";
  // A staged plan's top-level span is only its first stage. start..end spans
  // every stage for callers that need one range; excerpts read `stages`.
  const stages = isExtract ? extractMethodStages(plan!) : [];
  if (stages.length >= 2) {
    return { start: stages[0]!.span.start, end: stages[stages.length - 1]!.span.end, extraction: null, stages };
  }
  const extraction = isExtract ? extractMethodPlan(plan!) : null;
  if (extraction?.span) return { ...extraction.span, extraction, stages: [] };
  if (!step.line_start) return null;
  return { start: step.line_start, end: step.line_end ?? step.line_start, extraction, stages: [] };
}

export interface SplitGroup {
  name: string | null;
  symbols: string[];
  suggested_file: string | null;
}

export function splitGroups(plan: RefactoringPlan): SplitGroup[] {
  const groups = plan.plan?.groups;
  if (!Array.isArray(groups)) return [];
  return groups.map((g) => {
    const rec = (g ?? {}) as Record<string, unknown>;
    return {
      name: typeof rec.name === "string" ? rec.name : null,
      symbols: Array.isArray(rec.symbols) ? (rec.symbols as string[]) : [],
      suggested_file: typeof rec.suggested_file === "string" ? rec.suggested_file : null,
    };
  });
}

/** The shared "core" symbols that stay in the original file (spine + leftovers).
 *  Empty when the plan carries no residual group. */
export function splitResidual(plan: RefactoringPlan): string[] {
  const residual = plan.plan?.residual as Record<string, unknown> | null | undefined;
  if (!residual || typeof residual !== "object") return [];
  const symbols = residual.symbols;
  return Array.isArray(symbols) ? (symbols as string[]) : [];
}

/** Whether the original path needs a back-compat re-export shim (Python/TS/…);
 *  false for same-package languages like Go where sibling files share scope. */
export function splitShimRequired(plan: RefactoringPlan): boolean {
  return (plan.plan as Record<string, unknown>)?.shim_required === true;
}

export interface SplitBlast {
  dependent_files: string[];
  dependent_count: number;
  import_rewrites: number;
}

export function splitBlast(plan: RefactoringPlan): SplitBlast {
  const br = (plan.blast_radius ?? {}) as Record<string, unknown>;
  return {
    dependent_files: Array.isArray(br.dependent_files) ? (br.dependent_files as string[]) : [],
    dependent_count: Number(br.dependent_count ?? 0),
    import_rewrites: Number(br.import_rewrites ?? 0),
  };
}

/** A one-line synopsis for the compact card — what the plan does, at a glance. */
export interface PerformancePlanDetail {
  opportunityId: string | null;
  strategy: string;
  safety: string;
  interventionSymbol: string | null;
  affectedLocations: Array<{
    file_path: string;
    function_name?: string | null;
    line_start?: number | null;
    line_end?: number | null;
  }>;
  affectedLocationsTotal: number;
  paths: string[][];
  pathsTotal: number;
  truncated: boolean;
}

export function performancePlanDetail(plan: RefactoringPlan): PerformancePlanDetail {
  const value = plan.plan ?? {};
  const locations = Array.isArray(value.affected_locations) ? value.affected_locations : [];
  const paths = Array.isArray(value.paths) ? value.paths : [];
  return {
    opportunityId: typeof value.opportunity_id === "string" ? value.opportunity_id : null,
    strategy: typeof value.strategy === "string" ? value.strategy : "performance intervention",
    safety: typeof value.safety === "string" ? value.safety : "advisory",
    interventionSymbol:
      typeof value.intervention_symbol === "string" ? value.intervention_symbol : null,
    affectedLocations: locations.filter(
      (item): item is PerformancePlanDetail["affectedLocations"][number] =>
        Boolean(
          item &&
          typeof item === "object" &&
          typeof (item as { file_path?: unknown }).file_path === "string",
        ),
    ),
    affectedLocationsTotal: Number(value.affected_locations_total ?? locations.length),
    paths: paths.filter(
      (item): item is string[] =>
        Array.isArray(item) && item.every((node) => typeof node === "string"),
    ),
    pathsTotal: Number(value.paths_total ?? paths.length),
    truncated: value.evidence_truncated === true,
  };
}

export function planSynopsis(plan: RefactoringPlan): string {
  switch (plan.refactoring_type) {
    case "extract_class": {
      const n = extractClassGroups(plan).filter(
        (g) => g.methods.length > 0 || g.fields.length > 0,
      ).length;
      return `Split into ${n} cohesive class${n === 1 ? "" : "es"}`;
    }
    case "extract_helper": {
      const occ = extractHelperOccurrences(plan);
      const lines = Number(plan.evidence?.duplicated_lines ?? 0);
      return `${occ.length} duplicate${occ.length === 1 ? "" : "s"}${
        lines ? ` · ${lines} lines` : ""
      }`;
    }
    case "extract_method": {
      const em = extractMethodPlan(plan);
      const lines = em.span ? em.span.end - em.span.start + 1 : 0;
      const helper = em.needs_async ? "an async helper" : "a helper";
      return lines ? `Extract ${lines} line${lines === 1 ? "" : "s"} into ${helper}` : "Extract a helper method";
    }
    case "move_method": {
      const mv = moveTarget(plan);
      return mv ? `${mv.from_class} → ${mv.to_class}` : "Move method";
    }
    case "break_cycle": {
      const members = cycleMembers(plan).length;
      const edges = cutEdges(plan).length;
      return `${members} files · cut ${edges} edge${edges === 1 ? "" : "s"}`;
    }
    case "split_file": {
      const n = splitGroups(plan).length;
      return `Split into ${n} module${n === 1 ? "" : "s"}`;
    }
    case "performance_fix": {
      const detail = performancePlanDetail(plan);
      return `${detail.strategy.replaceAll("_", " ")} at ${detail.interventionSymbol ?? plan.target_symbol}`;
    }
    default:
      return "";
  }
}

/** The files this refactoring drags along, read from whichever blast-radius
 *  shape the type carries. */
export function blastFiles(plan: RefactoringPlan): string[] {
  const br = plan.blast_radius ?? {};
  for (const key of ["files", "dependent_files"] as const) {
    const v = br[key];
    if (Array.isArray(v)) return v as string[];
  }
  return [];
}

export function blastCount(plan: RefactoringPlan): number {
  const br = plan.blast_radius ?? {};
  for (const key of ["file_count", "dependents_count", "dependent_count", "callers"] as const) {
    const v = br[key];
    if (typeof v === "number" && v) return v;
  }
  return blastFiles(plan).length;
}

// ── Evidence + win framing (shared by the inspector and the modal) ─────────

export const EVIDENCE_LABELS: Record<string, string> = {
  lcom4: "LCOM4",
  method_count: "Methods",
  field_count: "Fields",
  wmc: "WMC",
  occurrence_count: "Occurrences",
  duplicated_lines: "Duplicated lines",
  co_change_count: "Co-changes",
  foreign_calls: "Calls to target",
  own_calls: "Calls to own class",
  own_distance: "Distance to own",
  target_distance: "Distance to target",
  cycle_size: "Cycle size",
  edge_count: "Edges in cycle",
  cut_count: "Edges to cut",
  file_nloc: "File NLOC",
  symbol_count: "Symbols",
  group_count: "Groups",
  modularity: "Modularity",
  intra_edges: "Cohesive edges",
  cut_edges: "Cut edges",
  slice_nloc: "Extracted lines",
  ccn_removed: "Complexity removed",
  observations_total: "Observations",
  affected_files_total: "Affected files",
};

export function evidenceRows(plan: RefactoringPlan): { label: string; value: string }[] {
  const rows: { label: string; value: string }[] = [];
  for (const [key, label] of Object.entries(EVIDENCE_LABELS)) {
    const v = plan.evidence?.[key];
    if (typeof v === "number" && Number.isFinite(v)) {
      rows.push({
        label,
        value: Number.isInteger(v) ? String(v) : v.toFixed(2),
      });
    }
  }
  return rows;
}

export interface PlanWin {
  /** A health-score win is rendered as the hero; the rest are supporting. */
  hero?: boolean;
  label: string;
}

// ── Generated code (the opt-in LLM enrichment result) ─────────────────────

export type VerdictTone = "pass" | "fail" | "neutral";

export interface GeneratedVerdict {
  tone: VerdictTone;
  /** Short headline, e.g. "Cohesion improved" / "Self-check skipped". */
  label: string;
  /** Optional supporting detail (the metric deltas, or the skip reason). */
  detail?: string;
}

function fmtMetric(value: unknown): string | null {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  return Number.isInteger(value) ? String(value) : value.toFixed(2);
}

/**
 * Read a generation self-check into a single verdict for the UI. Extract Class
 * reports an LCOM4 + TCC before/after delta; Split File reports whether the
 * generated files are below the size floor and the symbols are cleanly
 * partitioned. Any skipped/absent check — and any type without a self-check —
 * returns a neutral note rather than a false pass.
 */
export function generatedVerdict(result: GeneratedCode): GeneratedVerdict | null {
  const v = result.validation;
  if (!v || typeof v !== "object") return null;
  const status = v.status;
  if (status === "skipped") {
    const reason = typeof v.reason === "string" ? v.reason : null;
    return {
      tone: "neutral",
      label: "Self-check skipped",
      ...(reason ? { detail: reason } : {}),
    };
  }
  if (status !== "checked") return null;

  if (result.refactoring_type === "extract_method") {
    const improved = v.improved === true;
    const parts: string[] = [];
    const before = fmtMetric(v.original_ccn);
    const after = fmtMetric(v.residual_ccn);
    if (before !== null && after !== null) parts.push(`CCN ${before} → ${after}`);
    const fns = fmtMetric(v.function_count);
    if (fns !== null) parts.push(`${fns} functions`);
    return {
      tone: improved ? "pass" : "fail",
      label: improved ? "Complexity reduced" : "Complexity not reduced",
      ...(parts.length ? { detail: parts.join(" · ") } : {}),
    };
  }

  if (result.refactoring_type === "split_file") {
    const improved = v.improved === true;
    const parts: string[] = [];
    const files = fmtMetric(v.file_count);
    if (files !== null) parts.push(`${files} files`);
    const maxN = fmtMetric(v.max_file_nloc);
    if (maxN !== null) parts.push(`max ${maxN} NLOC`);
    const dups = Array.isArray(v.duplicated_symbols) ? v.duplicated_symbols.length : 0;
    if (dups) parts.push(`${dups} symbol${dups === 1 ? "" : "s"} duplicated`);
    return {
      tone: improved ? "pass" : "fail",
      label: improved ? "Cleanly partitioned" : "Partition incomplete",
      ...(parts.length ? { detail: parts.join(" · ") } : {}),
    };
  }

  const improved = v.improved === true;
  const parts: string[] = [];
  const beforeL = fmtMetric(v.before_lcom4);
  const afterL = fmtMetric(v.after_max_lcom4);
  if (beforeL !== null && afterL !== null) parts.push(`LCOM4 ${beforeL} → ${afterL}`);
  const beforeT = fmtMetric(v.before_tcc);
  const afterT = fmtMetric(v.after_min_tcc);
  if (beforeT !== null && afterT !== null) parts.push(`TCC ${beforeT} → ${afterT}`);
  const classes = fmtMetric(v.class_count);
  if (classes !== null) parts.push(`${classes} classes`);

  return {
    tone: improved ? "pass" : "fail",
    label: improved ? "Cohesion improved" : "Cohesion not improved",
    ...(parts.length ? { detail: parts.join(" · ") } : {}),
  };
}

/** The concrete payoff of applying a plan, framed as wins for the "what you
 *  gain" band. The health delta (if any) leads as the hero. */
export function planWins(plan: RefactoringPlan): PlanWin[] {
  const wins: PlanWin[] = [];
  if (plan.impact_delta > 0) {
    wins.push({
      hero: true,
      label: `+${plan.impact_delta.toFixed(1)} health recovered`,
    });
  }
  switch (plan.refactoring_type) {
    case "extract_class": {
      const n = extractClassGroups(plan).filter(
        (g) => g.methods.length > 0 || g.fields.length > 0,
      ).length;
      if (n)
        wins.push({
          label: `${n} focused, single-responsibility class${n === 1 ? "" : "es"}`,
        });
      break;
    }
    case "extract_helper": {
      const occ = extractHelperOccurrences(plan).length;
      const lines = Number(plan.evidence?.duplicated_lines ?? 0);
      const existing = extractHelperReuse(plan)?.existing_symbol.split("::").pop();
      const name = existing ?? extractHelperDetail(plan).suggestedName;
      if (occ)
        wins.push({
          label: name
            ? `${occ} duplicate cop${occ === 1 ? "y" : "ies"} collapsed into ${name}()`
            : `${occ} duplicate cop${occ === 1 ? "y" : "ies"} collapsed to one`,
        });
      if (lines) wins.push({ label: `~${lines} duplicated lines removed` });
      break;
    }
    case "extract_method": {
      const em = extractMethodPlan(plan);
      const ccn = Number(plan.evidence?.ccn_removed ?? 0);
      const stages = extractMethodStages(plan);
      if (stages.length >= 2) {
        // Every stage moves, not only the first span the plan's top level carries.
        const lines = stagedLineCount(plan);
        if (lines) wins.push({ label: `${lines} lines lifted into ${stages.length} helpers` });
      } else if (em.span) {
        const lines = em.span.end - em.span.start + 1;
        wins.push({
          label: `${lines} line${lines === 1 ? "" : "s"} lifted into a focused helper`,
        });
      }
      if (ccn)
        wins.push({
          label: `-${ccn} cyclomatic complexity on the original method`,
        });
      break;
    }
    case "move_method": {
      const mv = moveTarget(plan);
      if (mv) wins.push({ label: `${mv.method} lives with the data it uses` });
      break;
    }
    case "break_cycle": {
      const members = cycleMembers(plan).length;
      const edges = cutEdges(plan).length;
      if (members) wins.push({ label: `${members} files untangled` });
      if (edges)
        wins.push({
          label: `${edges} import edge${edges === 1 ? "" : "s"} cut`,
        });
      break;
    }
    case "split_file": {
      const n = splitGroups(plan).length;
      const blast = splitBlast(plan);
      if (n)
        wins.push({
          label: `${n} focused module${n === 1 ? "" : "s"} from one file`,
        });
      if (blast.import_rewrites > 0) {
        wins.push({
          label: `${blast.import_rewrites} dependent file${
            blast.import_rewrites === 1 ? "" : "s"
          } to re-point`,
        });
      } else if (blast.dependent_count > 0) {
        wins.push({
          label: `${blast.dependent_count} dependent${
            blast.dependent_count === 1 ? "" : "s"
          }, zero import edits`,
        });
      }
      break;
    }
    case "performance_fix": {
      const detail = performancePlanDetail(plan);
      wins.push({
        label: `${detail.affectedLocationsTotal} repeated call site${detail.affectedLocationsTotal === 1 ? "" : "s"} addressed at one intervention`,
      });
      break;
    }
  }
  return wins;
}

// ── Structural vs local ───────────────────────────────────────────────────

/**
 * The types that change a file's shape rather than its insides.
 *
 * This split is what the surface is organised around, and it came from the
 * distribution rather than from taste: on a real index Extract Helper and
 * Extract Method are 96% of all plans and 89% of everything is rated small
 * effort, so "all plans" is overwhelmingly a list of local tidy-ups you do
 * while you are already in the file. The rest change how the codebase is laid
 * out, are worth planning, and are few enough to rank by hand.
 */
export const STRUCTURAL_TYPES: readonly RefactoringType[] = [
  "split_file",
  "break_cycle",
  "extract_class",
  "move_method",
];

export function isStructural(plan: RefactoringPlan): boolean {
  return (STRUCTURAL_TYPES as readonly string[]).includes(plan.refactoring_type);
}

/** A plan's coordinates on the structural map, or null when either figure is
 *  missing. 0 means "not measured" for both — a repo with no health pass has no
 *  line counts, and plotting those at the origin would invent a cluster. */
export function planPoint(plan: RefactoringPlan): { x: number; y: number } | null {
  const x = plan.dependents ?? 0;
  const y = plan.file_nloc ?? 0;
  return x > 0 && y > 0 ? { x, y } : null;
}

/**
 * Below this many plottable points the map is not worth its height: a scatter
 * with four dots asks the reader to decode two axes to learn less than four
 * rows would tell them. The section falls back to rows only.
 */
export const MAP_MIN_POINTS = 8;

/**
 * The evidence behind a plan, as one sentence.
 *
 * `planSynopsis` says what the plan *is* ("Split into 6 modules"). This says
 * why it was proposed, in the numbers the detector actually recorded, because
 * the ranked plans at the top of the page are the ones a reader has to decide
 * about rather than skim. Returns "" when the evidence dict is empty, so a
 * caller renders nothing rather than an empty clause.
 */
export function planReason(plan: RefactoringPlan): string {
  const ev = plan.evidence ?? {};
  const num = (key: string): number => Number(ev[key] ?? 0);

  switch (plan.refactoring_type) {
    case "performance_fix": {
      const detail = performancePlanDetail(plan);
      const rationale = typeof plan.evidence?.rationale === "string" ? plan.evidence.rationale : "";
      return `${detail.safety === "proven" ? "Proven" : "Advisory"} ${detail.strategy.replaceAll("_", " ")} across ${detail.affectedLocationsTotal} affected call site${detail.affectedLocationsTotal === 1 ? "" : "s"}.${rationale ? ` ${rationale}` : ""}`;
    }
    case "split_file": {
      const parts: string[] = [];
      const nloc = num("file_nloc");
      const symbols = num("symbol_count");
      const groups = num("group_count") || splitGroups(plan).length;
      if (nloc && symbols && groups) {
        parts.push(
          `${formatNumber(nloc)} lines and ${symbols} symbols that fall into ${groups} groups the imports already respect`,
        );
      }
      const cut = num("cut_edges");
      const intra = num("intra_edges");
      if (intra) {
        parts.push(
          cut === 0
            ? `No edges cross a seam`
            : `${cut} of ${intra} internal edges cross a seam`,
        );
      }
      const cochange = num("cochange_edges");
      if (cochange) parts.push(`${cochange} pairs of these symbols keep changing together`);
      return parts.join(". ") + (parts.length ? "." : "");
    }
    case "break_cycle": {
      const size = num("cycle_size") || cycleMembers(plan).length;
      const edges = num("edge_count");
      const cuts = num("cut_count") || cutEdges(plan).length;
      if (!size) return "";
      const inside = isInsideFolder(plan) ? ", all inside one folder" : "";
      return `${size} modules import each other in a ring${
        edges ? ` across ${edges} edges` : ""
      }${inside}. ${cuts} cut${cuts === 1 ? "" : "s"} open${cuts === 1 ? "s" : ""} it.`;
    }
    case "extract_class": {
      const methods = num("method_count");
      const fields = num("field_count");
      const lcom = num("lcom4");
      if (!methods) return "";
      return `${methods} methods and ${fields} fields in one class, splitting into ${
        lcom || 2
      } groups that share no state.`;
    }
    case "move_method": {
      const foreign = num("foreign_calls");
      const own = num("own_calls");
      if (!foreign) return "";
      return `Reaches into the other class ${foreign} times against ${own} call${
        own === 1 ? "" : "s"
      } to its own.`;
    }
    case "extract_method": {
      const slice = num("slice_nloc");
      const ccn = num("ccn_removed");
      if (!slice) return "";
      return `${slice} lines doing one separable job${
        ccn ? `, carrying ${ccn} of the function's decision points` : ""
      }.`;
    }
    case "extract_helper": {
      const occ = num("occurrence_count") || extractHelperOccurrences(plan).length;
      const lines = num("duplicated_lines");
      if (!occ) return "";
      return `The same ${lines ? `${lines}-line ` : ""}block appears at ${occ} sites.`;
    }
    default:
      return "";
  }
}
