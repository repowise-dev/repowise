/**
 * A file's inbound count in words. In Go and Swift an import names a package or
 * module and not a file (`import_unit`), so the count is that unit's: the text
 * says so, and a zero there is unknown rather than "nothing uses it".
 */
export function dependentsOf(unit: string | null | undefined): string {
  return unit ? `its ${unit}` : "this one";
}

/** "3 files depend on this one" without the count, for copy that styles the figure. */
export function dependVerb(count: number, unit?: string | null): string {
  return `${count === 1 ? "file depends" : "files depend"} on ${dependentsOf(unit)}`;
}

/** "13 dependents", or "13 dependents of its package". */
export function dependentsText(count: number, unit?: unknown): string {
  const noun = count === 1 ? "dependent" : "dependents";
  return `${count} ${noun}${typeof unit === "string" && unit ? ` of ${dependentsOf(unit)}` : ""}`;
}

/** True where a zero count does not mean that nothing uses the file. */
export function usersUnknown(count: number, unit?: string | null): boolean {
  return count === 0 && Boolean(unit);
}

export function usersUnknownText(unit: string): string {
  return `own users not known: an import names its ${unit}, not the file`;
}
