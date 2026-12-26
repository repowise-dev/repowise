/** The heading over the symbol table. */
export function SymbolIndexHeader() {
  return (
    <div>
      <h1 className="mb-1 text-xl font-semibold text-[var(--color-text-primary)]">Symbols</h1>
      <p className="text-sm text-[var(--color-text-secondary)]">
        Every function, class and export in the index, with how important and how complex each one
        is.
      </p>
    </div>
  );
}
