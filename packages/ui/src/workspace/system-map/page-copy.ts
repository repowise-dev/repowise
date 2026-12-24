/**
 * The words the system page says. English here; a host with a message catalog
 * passes its own. Plain data and string builders, no React.
 */

import { formatNumber } from "../../lib/format";
import { nodeKind } from "./node-kinds";
import type { LinkRole } from "./system-view";
import type { UnreadWhat } from "./unread";

const plural = (n: number, one: string, many = `${one}s`) => `${formatNumber(n)} ${n === 1 ? one : many}`;

/** What an edge's links are, singular and plural. */
const UNIT: Record<string, [string, string]> = {
  http: ["route", "routes"],
  outside_call: ["call", "calls"],
  grpc: ["gRPC method", "gRPC methods"],
  grpc_service: ["gRPC service", "gRPC services"],
  socket: ["socket channel", "socket channels"],
  event: ["topic", "topics"],
  db: ["table", "tables"],
  same_table: ["same table name", "same table names"],
  package: ["import", "imports"],
  co_change: ["file pair", "file pairs"],
};

/** What a part provides, singular and plural, by contract type. */
const PROVIDED: Record<string, [string, string]> = {
  http: ["route", "routes"],
  grpc: ["gRPC service", "gRPC services"],
  socket: ["socket channel", "socket channels"],
  topic: ["topic", "topics"],
  data: ["table", "tables"],
  code: ["export", "exports"],
};

const UNMATCHED_REASON: Record<string, string> = {
  no_provider: "to a route not found here",
  external_host: "to a third-party host",
  internal_only: "inside its own service",
  unlinked: "with a provider that did not match",
  ambiguous_provider: "to a route several repositories serve",
};

const ROLE: Record<LinkRole, string> = {
  calls: "Calls",
  messages: "Messages",
  data: "Data",
  packages: "Packages",
  tables: "Same table name",
  history: "Shared history",
};

/** The same in the middle of a sentence: "only linked by a table name". */
const LINKED_BY: Record<LinkRole, string> = { calls: "calls", messages: "messages", data: "data", packages: "packages", tables: "a table name", history: "shared history" };

/** What the map could not show, counted under it. */
export type GapWhat = "notFound" | "packagesOnly" | "namesOrHistory" | "notPlaced";

const GAP: Record<GapWhat, (n: number) => string> = {
  notFound: (n) => `${plural(n, "part")} without a connection`,
  packagesOnly: (n) => `${formatNumber(n)} linked only as packages`,
  namesOrHistory: (n) => `${formatNumber(n)} linked only by a table name or shared history`,
  notPlaced: (n) => `${plural(n, "name")} in deploy files not matched to code`,
};

const UNREAD: Record<UnreadWhat, (n: number) => string> = {
  messages: (n) => `${plural(n, "file")} with messages in a form that could not be read.`,
  calls: (n) => `${plural(n, "file")} with calls in a form that could not be read.`,
  addresses: (n) => `${plural(n, "call")} to an address that could not be read.`,
  topics: (n) => `${plural(n, "message")} to a topic whose name could not be read.`,
  routes: (n) => `${plural(n, "route")} whose full path could not be read.`,
};

const NOTE: Record<string, (names: string) => string> = {
  no_deploy_files: (names) => `No deploy file found in ${names}.`,
  nothing_found: (names) => `Nothing that runs was found in ${names}.`,
  libraries_not_read: (names) => `What the services of ${names} ship could not be read, so calls in its shared code may be missing.`,
};

const RELATION: Record<string, string> = {
  publishes: "sends",
  delivers: "receives",
  writes: "writes",
  reads: "reads",
  uses: "uses, direction not known",
};

const ENDS: Record<string, readonly [string, string]> = {
  event: ["received in", "sent from"],
  db: ["used in", "defined in"],
};

export const SYSTEM_PAGE_COPY = {
  searchLabel: "Find a service, system or route",
  searchServices: "Services",
  searchGroups: "Systems",
  searchRoutes: "Routes",
  searchNone: "Nothing by that name",
  searchRoutesLoading: "Searching routes",
  routeCallers: (consumer: string, others: number) => (others > 0 ? `${consumer} and ${formatNumber(others)} more call it` : `${consumer} calls it`),
  routeProvider: (provider: string) => `served by ${provider}`,
  /** A route found by a file at one of its ends, not by its own name. */
  routeFile: (ends: string, file: string) => `${ends}, found in ${file}`,

  /** The words before each end's file in an evidence row: the consumer's, then the provider's. */
  ends: (kind: string): readonly [string, string] => ENDS[kind] ?? ["called from", "served by"],
  kind: (kind: string) => nodeKind(kind).label,
  /** What a unit does with a topic or a store. */
  relation: (kind: string) => RELATION[kind] ?? "uses it",
  fromConfig: "from its configuration",
  deployed: "Named in a deploy file",
  noDeployFile: "Can run, no deploy file found",
  readFrom: "Read from",
  /** Longer than the list of what it declares, which is direct only. */
  ships: (names: string) => `Ships ${names}, directly or through other packages.`,
  builtFrom: "Built from",
  noReader: "No reader found.",
  noSender: "No sender found.",
  /** Not the same as none: the server did not say. */
  readersUnknown: "Who reads it is not known.",
  sendersUnknown: "Who sends to it is not known.",
  /** A link that may belong to another part. */
  likely: (what: string) => `likely ${what}`,
  namesOnly: "This view lists topics and outside systems only. The services that use them are not part of it.",
  notPlaced: (names: string) => `Not placed, as no code here was matched: ${names}.`,
  partCount: (n: number) => plural(n, "service"),

  mapLabel: "Map",
  showKinds: "Show",
  showLinks: "Links",
  role: (role: LinkRole) => ROLE[role],
  linkedBy: (role: LinkRole) => LINKED_BY[role],
  allHidden: "Every part is hidden. Turn on a kind above to see it.",
  zoomIn: "Zoom in",
  zoomOut: "Zoom out",
  zoomFit: "Fit",

  bandFront: "Front",
  bandNoCaller: "No caller found",
  /** Some are called in a loop, or a caller may be in a file that was not read. */
  bandFirst: "Where the calls found start",
  bandServices: "Services",
  bandServicesAndCode: "Services and the code they use",
  /** "Found in code": a system reached only through its own package may be missing. */
  bandOutside: (n: number) => `Outside this workspace, found in code: ${formatNumber(n)}`,
  outsideNote: "Outside systems are those whose address was found in code. One used only through its own package can be missing.",
  /** Links are named only when the filter leaves them out. */
  bandShared: (n: number, roles: readonly string[]) => (roles.length ? `Shared code, only linked by ${roles.join(", ")}: ${formatNumber(n)}` : `Shared code: ${formatNumber(n)}`),
  bandHidden: (n: number, roles: readonly string[]) =>
    roles.length ? `Only linked by ${roles.join(", ")}: ${formatNumber(n)}` : `Linked only to parts that are hidden: ${formatNumber(n)}`,
  bandLoose: (n: number) => `No connection found yet: ${formatNumber(n)}`,

  keyLine: "Call or data use, thicker for more",
  keyMessage: "Message",
  keyPackage: "Package, imported or declared",
  keyTable: "Same table name, not a call",
  keyHistory: "Files changed together",

  whatIf: "What if this changes?",
  followRequest: "Follow a request",
  traceChange: (name: string) => `If ${name} changes`,
  traceRequest: (name: string) => `A request from ${name}`,
  traceStart: "It starts here.",
  /** At which step of a trace a box is reached, for a screen reader. */
  atStep: (n: number) => `step ${formatNumber(n)}`,
  traceStep: (at: number, last: number) => `Step ${formatNumber(at)} of ${formatNumber(last)}`,
  traceNone: "Nothing found further on. A link that was not read would not show here.",
  stepsMissing: "Steps may be missing: not every connection is found.",
  traceBack: "Back",
  traceNext: "Next step",
  traceDone: "Done",
  backToAll: "Show all",
  systems: "Systems, most used first",
  allParts: "All services",
  /** The table's title when topics, stores or outside systems are listed too. */
  allWithOthers: "Services and what they use",
  partsIn: (system: string) => `Services in ${system}`,
  colSystem: "System",
  colPart: "Name",
  colParts: "Services",
  colUsedBySystems: "Systems using it",
  colUsesSystems: "Systems it uses",
  colCalledBy: "Called by",
  colCalls: "Calls",
  colData: "Data and queues",
  colOutside: "Outside systems, found in code",
  colChange: "If it changes",
  colReach: "What a request reaches",
  colDeclares: "Packages it declares",
  colDeclaredBy: "Declared by",
  directOnly: "Named in its manifest. Packages those bring along are not listed.",
  repoRoot: "repository root",
  colOthers: "Also linked by",
  tooLarge: "Too many services and connections to draw at a readable size. Open a system or a service to see what surrounds it.",
  tooLargeParts: "Too many services and connections to draw at a readable size. Open a service to see what surrounds it.",
  moreNames: (n: number) => `and ${formatNumber(n)} more`,
  showAll: (n: number) => `Show all ${formatNumber(n)}`,
  showMore: (n: number) => `Show ${formatNumber(n)} more`,
  showUnlinked: (n: number) => `Show ${formatNumber(n)} without a connection`,
  showFewer: "Show fewer",

  /** Bare numbers: a neighbour can be a service, a topic, a store or an outside system. */
  usedByCount: (n: number) => `Used by ${formatNumber(n)}`,
  usesCount: (n: number) => `Uses ${formatNumber(n)}`,
  usedByNone: "No user found",
  usesNone: "Uses nothing found",
  neighbourCount: (links: number) => plural(links, "connection"),
  neighbourNote: "Connections are calls, messages and shared tables that were found.",
  systemSize: (parts: number, repos: number) => `${plural(parts, "service")} in ${plural(repos, "repository", "repositories")}`,
  inRepo: (repo: string) => `in ${repo}`,
  provided: (type: string, n: number) => plural(n, ...(PROVIDED[type] ?? ["other contract", "other contracts"])),

  notEverything: "Not everything is found.",
  missingLine: "A missing line is a gap in what was read, not proof that two parts never talk.",
  gap: (what: GapWhat, n: number) => GAP[what](n),
  showMissing: "Show what is missing",
  notFound: (names: string) => `No connection found yet for ${names}.`,
  nothingRead: (repos: string) => `nothing that calls or is called was found in ${repos}`,
  packagesOnly: (names: string) => `Linked only as packages: ${names}.`,
  namesOrHistory: (names: string) => `Linked only by a table name or shared history: ${names}.`,
  /** What the reader of the running parts could not find, by its code; null for a code this build does not know. */
  note: (code: string, names: string): string | null => NOTE[code]?.(names) ?? null,
  /** Beside "none found", when files of the repository were not read. */
  mayBeMissing: "Not every file here could be read, so there may be some.",
  /** Opens the list of what was not read near a part. */
  notRead: (repo: string) => `Some files in ${repo} could not be read`,
  unread: (what: UnreadWhat, n: number) => UNREAD[what](n),
  gone: "What this link names is not on this map.",
  candidate: "Likely, check the evidence",
  noDirection: "No arrow: direction not known",
  evidencePartial: "Partial evidence",
  evidenceInsufficient: "Not determined",

  clear: "Clear",
  openRepo: "Open repository",
  openCode: "Open in Architecture",
  copyPrompt: "Plan a change",
  promptCopied: "Copied",
  promptFailed: "Couldn't copy",
  calledByNone: "No caller found. Callers outside this workspace are not counted.",
  callsNoneInside: "No call to another part found.",
  callsNone: "No call found.",
  dataNone: "None found.",
  importsFrom: (what: string) => `${what} from it`,
  importedBy: (what: string) => `${what} of this`,
  /** One reason some calls matched nothing, after their count. */
  unmatchedReason: (reason: string, n: number) => `${formatNumber(n)} ${UNMATCHED_REASON[reason] ?? "for another reason"}`,
  unmatchedCalls: (n: number, reasons: string) => `${plural(n, "more call")} matched nothing in this workspace: ${reasons}.`,
  publishesTo: (what: string) => `sends ${what}`,
  readsFrom: (what: string) => `receives ${what}`,
  usesTables: (what: string) => `uses ${what} it defines`,
  definesTables: (what: string) => `uses ${what} defined here`,
  count: (unit: string, n: number) => {
    const [one, many] = UNIT[unit] ?? ["link", "links"];
    return plural(n, one, many);
  },

  impactLoading: "Checking what depends on it",
  impactFailed: "Could not check what depends on it.",
  impactUnknown: "Cannot tell. No connection was found to or from this service, so what depends on it was not seen.",
  impactMapOnly: "No link on this map leads to it. What else may depend on it was not checked.",
  impactNone: "Nothing found that depends on it. A caller that was not read would not show here.",
  impactCount: (n: number) => `Can affect ${plural(n, "part")}.`,
  reachCount: (n: number) => `Reaches ${plural(n, "part")}.`,
  impactListed: (n: number) => `The list holds the ${formatNumber(n)} most affected.`,
  impactDirect: "directly",
  impactSteps: (n: number) => `${plural(n, "step")} away`,

  /** Before the manifest that names a package. */
  declaredIn: "declared in",
  changedTogether: (n: number) => `Changed together in ${plural(n, "commit")}`,
  evidenceLoading: "Loading the evidence",
  evidenceFailed: "Could not load the evidence.",
  evidenceNone: "No stored evidence for this connection.",
  evidenceMore: (shown: number, total: number) => `Showing ${formatNumber(shown)} of ${formatNumber(total)}.`,
  showPart: (name: string) => `Show ${name}`,

  announcePart: (name: string) => `Showing ${name}`,
  announceAll: "Showing the whole system",
};

export type SystemPageCopy = typeof SYSTEM_PAGE_COPY;
