/**
 * The words the system page says. English here; a host with a message catalog
 * passes its own. Plain data and string builders, no React.
 */

import { formatNumber } from "../../lib/format";
import { nodeKindLabel } from "./node-kinds";

const plural = (n: number, one: string, many = `${one}s`) => `${formatNumber(n)} ${n === 1 ? one : many}`;

/** What an edge's links are, singular and plural. */
const UNIT: Record<string, [string, string]> = {
  http: ["route", "routes"],
  grpc: ["gRPC method", "gRPC methods"],
  grpc_service: ["gRPC service", "gRPC services"],
  socket: ["socket channel", "socket channels"],
  event: ["topic", "topics"],
  db: ["table", "tables"],
};

/** What a part provides, singular and plural, by contract type. */
const PROVIDED: Record<string, [string, string]> = {
  http: ["route", "routes"],
  grpc: ["gRPC service", "gRPC services"],
  socket: ["socket channel", "socket channels"],
  topic: ["topic", "topics"],
  data: ["table", "tables"],
};

const UNMATCHED_REASON: Record<string, string> = {
  no_provider: "to a route not found here",
  external_host: "to a third-party host",
  internal_only: "inside its own service",
  unlinked: "with a provider that did not match",
  ambiguous_provider: "to a route several repositories serve",
};

/** Kinds only the run view has; the system graph's come from the node-kind registry. */
const RUN_KIND: Record<string, string> = {
  app: "Service",
  worker: "Worker",
  job: "Job",
  client: "Client",
  gateway: "Gateway",
  topic: "Topic",
  store: "Data store",
  outside: "Outside this workspace",
  unplaced: "Not placed",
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
  kind: (kind: string) => RUN_KIND[kind] ?? nodeKindLabel(kind),
  /** What a unit does with a topic or a store. */
  relation: (kind: string) => RELATION[kind] ?? "uses it",
  fromConfig: "from its configuration",
  deployed: "Named in a deploy file",
  noDeployFile: "Can run, no deploy file found",
  readFrom: "Read from",
  ships: (names: string) => `Ships ${names}.`,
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
  colChange: "If it changes",
  tooLarge: "Too many services and connections to draw at a readable size. Open a system or a service to see what surrounds it.",
  tooLargeParts: "Too many services and connections to draw at a readable size. Open a service to see what surrounds it.",
  tooNarrow: "The drawing needs a wider screen. Open a service to see what surrounds it.",
  moreNames: (n: number) => `and ${formatNumber(n)} more`,
  showAll: (n: number) => `Show all ${formatNumber(n)}`,
  showMore: (n: number) => `Show ${formatNumber(n)} more`,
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

  notFound: (names: string) => `No connection found yet for ${names}. This is a gap in what was read, not proof that nothing calls it.`,
  nothingRead: (repos: string) => `nothing that calls or is called was found in ${repos}`,
  packagesOnly: (names: string) => `Linked only as packages: ${names}.`,
  gone: "What this link names is not on this map.",
  exact: "Found",
  candidate: "Likely, check the evidence",
  noDirection: "No arrow head: which way the data goes is not known",
  evidencePartial: "Partial evidence",
  evidenceInsufficient: "Not determined",

  clear: "Clear",
  openRepo: "Open repository",
  copyPrompt: "Plan a change",
  promptCopied: "Copied",
  promptFailed: "Couldn't copy",
  calledByNone: "No caller found. Callers outside this workspace are not counted.",
  callsNone: "No call found.",
  dataNone: "None found.",
  importsFrom: (names: string) => `Imports packages from ${names}.`,
  importedBy: (names: string) => `Its packages are imported by ${names}.`,
  /** One reason some calls matched nothing, after their count. */
  unmatchedReason: (reason: string, n: number) => `${formatNumber(n)} ${UNMATCHED_REASON[reason] ?? "for another reason"}`,
  unmatchedCalls: (n: number, reasons: string) => `${plural(n, "more call")} matched nothing in this workspace: ${reasons}.`,
  publishesTo: (what: string) => `sends ${what}`,
  readsFrom: (what: string) => `receives ${what}`,
  usesTables: (what: string) => `uses ${what} it defines`,
  definesTables: (what: string) => `uses ${what} defined here`,
  count: (unit: string, n: number, atLeast: boolean) => {
    const [one, many] = UNIT[unit] ?? ["link", "links"];
    return atLeast ? `${plural(n, one, many)} or more` : plural(n, one, many);
  },

  impactLoading: "Checking what depends on it",
  impactFailed: "Could not check what depends on it.",
  impactUnknown: "Cannot tell. No connection was found to or from this service, so what depends on it was not seen.",
  impactNotFollowed: "Cannot tell. This check does not follow the kind of link listed here yet.",
  impactNone: "Nothing found that depends on it. A caller that was not read would not show here.",
  impactCount: (n: number) => `Can affect ${plural(n, "service")}.`,
  impactNotRead: "Worked out for services only.",
  impactListed: (n: number) => `The list holds the ${formatNumber(n)} most affected.`,
  impactDirect: "directly",
  impactSteps: (n: number) => `${plural(n, "step")} away`,

  evidenceLoading: "Loading the evidence",
  evidenceFailed: "Could not load the evidence.",
  evidenceNone: "No stored evidence for this connection.",
  evidenceMore: (shown: number, total: number) => `Showing ${formatNumber(shown)} of ${formatNumber(total)}.`,
  showPart: (name: string) => `Show ${name}`,

  announcePart: (name: string) => `Showing ${name}`,
  announceAll: "Showing the whole system",
};

export type SystemPageCopy = typeof SYSTEM_PAGE_COPY;
