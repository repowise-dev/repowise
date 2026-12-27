import type { ReactNode } from "react";
import {
  docDriftConfidenceTier,
  docDriftKindLabel,
  SUGGESTION_BASIS_LABELS,
  type DocDriftFinding,
  type DocDriftUnavailable,
} from "@repowise-dev/types/doc-drift";

import { formatNumber } from "../lib/format";

/** Which sentence a finding reads as. `other` is a class this build does not know. */
export type DocDriftSentence =
  | "path"
  | "link"
  | "heading"
  | "headingElsewhere"
  | "command"
  | "symbol"
  | "other";

/** A command is looked up in one place: `make x` in Makefiles, `npm run x` in package.json. */
export type LookedFor = Exclude<DocDriftSentence, "command" | "other"> | "makeTarget" | "script";

/** The two parts of a sentence that are names, already styled by the view. */
export interface DocDriftSentenceParts {
  name: ReactNode;
  /** The document that should hold the heading; only `headingElsewhere` uses it. */
  document: ReactNode;
}

/** Every string the drift view prints, in English unless the host translates it. */
export interface DocDriftLabels {
  summary: (findings: number, documents: number) => string;
  /** What the count covers. Always beside it: most references cannot be checked. */
  coverage: string;
  /** What one finding does not claim; closes the lede and the detail panel. */
  caution: string;
  newSinceUpdate: (count: number) => string;
  showing: (shown: number, total: number) => string;
  kindFilter: string;
  allKinds: string;
  /** Filter options, by `DocDriftKind`; an unknown class prints its slug. */
  kinds: Readonly<Record<string, string>>;
  /** Completes "Line 12 ...". */
  sentence: (sentence: DocDriftSentence, parts: DocDriftSentenceParts) => ReactNode;
  line: (line: number) => string;
  isNew: string;
  /** A guide often names a file it invented, so the finding is weaker. */
  mayBeExample: string;
  lessCertain: string;
  likelyNow: string;
  fixAll: string;
  fixOne: string;
  fixOneNamed: (document: string, line: number) => string;
  onlyDocument: (document: ReactNode) => ReactNode;
  showAll: string;
  nothingHere: string;
  loadError: string;
  refreshError: string;
  /** Said under `refreshError`: the rows are from the last answer that loaded. */
  staleRows: string;
  retry: string;
  asWritten: string;
  where: string;
  checked: string;
  /** What the check looked for and did not find. */
  looked: Readonly<Record<LookedFor, string>>;
  definedIn: (place: ReactNode, commit: ReactNode) => ReactNode;
  suggestionBasis: Readonly<Record<string, string>>;
  openDocument: string;
  promptTitle: string;
  promptDescription: string;
  /** Refusals, by cause; `unknown` is a cause this build does not know. */
  unavailable: Readonly<
    Partial<Record<DocDriftUnavailable | "unknown", { title: string; description: string }>>
  >;
}

const plural = (count: number, one: string, many: string) =>
  `${formatNumber(count)} ${count === 1 ? one : many}`;

const SENTENCES: Record<DocDriftSentence, (parts: DocDriftSentenceParts) => ReactNode> = {
  path: ({ name }) => <>names {name}, which does not exist</>,
  link: ({ name }) => <>links to {name}, which does not exist</>,
  heading: ({ name }) => <>links to the heading {name}, which this document does not have</>,
  headingElsewhere: ({ name, document }) => (
    <>
      links to the heading {name}, which {document} does not have
    </>
  ),
  command: ({ name }) => <>names the command {name}, which does not exist</>,
  symbol: ({ name }) => <>names {name}, which is no longer in the code</>,
  other: ({ name }) => <>names {name}, which could not be found</>,
};

export const DEFAULT_DOC_DRIFT_LABELS: DocDriftLabels = {
  summary: (findings, documents) =>
    `${plural(findings, "reference", "references")} in ${plural(documents, "document", "documents")} ${findings === 1 ? "does" : "do"} not match the repository`,
  coverage:
    "This covers only references the check can follow, so there may be others.",
  caution: "Each one is worth a look, not a proven mistake.",
  newSinceUpdate: (count) => `${formatNumber(count)} new since the last update.`,
  showing: (shown, total) =>
    `Showing the first ${formatNumber(shown)} of ${formatNumber(total)}.`,
  kindFilter: "Kind of reference",
  allKinds: "All kinds",
  kinds: {
    path: "Files",
    link: "Links",
    anchor: "Headings",
    command: "Commands",
    symbol: "Names in code",
  },
  sentence: (sentence, parts) => SENTENCES[sentence](parts),
  line: (line) => `Line ${line}`,
  isNew: "new",
  mayBeExample: "may be an example",
  lessCertain: "less certain",
  likelyNow: "Likely now",
  fixAll: "Fix these with AI",
  fixOne: "Fix with AI",
  fixOneNamed: (document, line) => `Fix ${document}:${line} with AI`,
  onlyDocument: (document) => <>Showing only {document}.</>,
  showAll: "Show all",
  nothingHere: "Nothing to fix here",
  loadError: "Couldn't load documentation drift",
  refreshError: "Couldn't refresh the list",
  staleRows: "The list below is from before.",
  retry: "Retry",
  asWritten: "The line as written",
  where: "Where in the document",
  checked: "What was checked",
  looked: {
    path: "No file in the repository has this name.",
    link: "No file exists at the path the link opens.",
    heading: "No heading in this document has that anchor.",
    headingElsewhere: "The linked document exists, but no heading in it has that anchor.",
    makeTarget: "No Makefile has a target with this name.",
    script: "No package.json has a script with this name.",
    symbol: "Nothing in the code has this name now.",
  },
  definedIn: (place, commit) => (
    <>
      When the line was written it was defined in {place} (commit {commit}).
    </>
  ),
  suggestionBasis: SUGGESTION_BASIS_LABELS,
  openDocument: "Open document",
  promptTitle: "Documentation fix prompt",
  promptDescription: "Hand the line, what was checked and the rules for fixing it to an agent.",
  unavailable: {},
};

/** The filter option for one class, falling back to the shared label or the slug. */
export function kindOption(labels: DocDriftLabels, kind: string): string {
  return labels.kinds[kind] ?? docDriftKindLabel(kind);
}

/** `%E4%B8%8D` reads as nothing; a malformed escape is shown as written. */
function readable(name: string): string {
  try {
    return decodeURIComponent(name);
  } catch {
    return name;
  }
}

export interface DescribedFinding {
  sentence: DocDriftSentence;
  name: string;
  /** The document that should hold the heading; empty when it is this one. */
  document: string;
  suggestion: string | null;
}

/** Which lookup came back empty, or null for a class this build does not know. */
export function lookedFor(finding: DocDriftFinding, sentence: DocDriftSentence): LookedFor | null {
  if (sentence === "other") return null;
  if (sentence !== "command") return sentence;
  return finding.target.startsWith("make:") ? "makeTarget" : "script";
}

/** What a finding says, from its structure rather than the engine's English `reason`. */
export function describeFinding(finding: DocDriftFinding): DescribedFinding {
  const suggestion = finding.suggestion ? readable(finding.suggestion) : null;
  const plain = (sentence: DocDriftSentence, name: string): DescribedFinding => ({
    sentence,
    name: readable(name),
    document: "",
    suggestion,
  });
  switch (finding.kind) {
    case "path":
    case "link":
      return plain(finding.kind, finding.target);
    // The target is `make:build` here; `make build` is what the document says.
    case "command":
    case "symbol":
      return plain(finding.kind, finding.raw || finding.target);
    case "anchor": {
      const hash = finding.target.indexOf("#");
      if (hash < 0) return plain("heading", finding.target);
      const host = finding.target.slice(0, hash);
      const elsewhere = host !== "" && host !== finding.file_path;
      return {
        ...plain(elsewhere ? "headingElsewhere" : "heading", finding.target.slice(hash)),
        document: elsewhere ? host : "",
      };
    }
    default:
      return plain("other", finding.target);
  }
}

/** The quiet words after a sentence. A near-certain, long-known finding has none. */
export function findingNotes(finding: DocDriftFinding, labels: DocDriftLabels): string[] {
  const notes: string[] = [];
  if (docDriftConfidenceTier(finding.confidence) !== "high") {
    notes.push(
      finding.origin === "path_no_candidate_in_guide" ? labels.mayBeExample : labels.lessCertain,
    );
  }
  if (finding.is_new) notes.push(labels.isNew);
  return notes;
}
