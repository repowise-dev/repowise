import { summarizeFixHistory } from "../lib/fix-history";

export interface SymbolWordsInput {
  kind: string;
  visibility?: string | null | undefined;
  is_async?: boolean | null | undefined;
  parent_name?: string | null | undefined;
  is_entry_point?: boolean | null | undefined;
  file_is_hotspot?: boolean | null | undefined;
  fix_count?: number | null | undefined;
  fix_last_at?: string | null | undefined;
}

/** What a symbol is, as one plain line: "method of Store, public, async, hotspot file, 3 fixes". */
export function symbolWords(symbol: SymbolWordsInput): string {
  const kind = (symbol.kind || "symbol").replace(/_/g, " ");
  return [
    symbol.parent_name ? `${kind} of ${symbol.parent_name}` : kind,
    symbol.visibility,
    symbol.is_async && "async",
    symbol.is_entry_point && "entry point",
    symbol.file_is_hotspot && "hotspot file",
    summarizeFixHistory(symbol.fix_count, symbol.fix_last_at)?.label,
  ]
    .filter(Boolean)
    .join(", ");
}

/** Importance is stored 0 to 1; every surface prints it 0 to 100. */
export function importancePercent(score: number): number {
  return Math.min(100, Math.max(0, Math.round(score * 100)));
}
