/** Caption for the dead view: "12 of 37 dead files in view" when the backend
 *  supplies a repo-wide total, or just the in-view count when it does not. */
export function deadCountText(inView: number, total: number | null): string {
  const files = (total ?? inView) === 1 ? "dead file" : "dead files";
  if (total === null) return `${inView} ${files} in view`;
  return inView < total
    ? `${inView} of ${total} ${files} in view; the rest are outside the loaded node set`
    : `Showing ${total === 1 ? "the one" : `all ${total}`} ${files}`;
}

/** Caption for the hot view. It draws the most committed files and what they
 *  use, flagged or not, so this says how many of them carry the flag. */
export function hotCountText(inView: number): string {
  if (inView === 0) return "No drawn file is flagged as a hotspot";
  return inView === 1
    ? "1 of the drawn files is flagged as a hotspot"
    : `${inView} of the drawn files are flagged as hotspots`;
}
