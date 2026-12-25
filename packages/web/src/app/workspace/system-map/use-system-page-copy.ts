"use client";

import { useMemo } from "react";
import { useTranslations } from "next-intl";
import { SYSTEM_PAGE_COPY, type SystemPageCopy } from "@repowise-dev/ui/workspace/system-map";

type PlainKey = { [K in keyof SystemPageCopy]: SystemPageCopy[K] extends string ? K : never }[keyof SystemPageCopy];
type PhraseKey = Exclude<keyof SystemPageCopy, PlainKey>;

/** The words with no values in them share their key with the catalog. */
const PLAIN = (Object.keys(SYSTEM_PAGE_COPY) as (keyof SystemPageCopy)[]).filter(
  (key): key is PlainKey => typeof SYSTEM_PAGE_COPY[key] === "string",
);
const PROVIDED = new Set(["http", "grpc", "socket", "topic", "data", "code"]);
const KINDS = new Set([
  ...["service", "app", "web", "frontend", "cli", "client", "gateway", "worker", "job", "library", "plugin"],
  ...["database", "store", "cache", "search", "queue", "topic", "external", "outside", "unplaced"],
]);
const RELATIONS = new Set(["publishes", "delivers", "writes", "reads", "uses"]);
const UNITS = new Set(["http", "outside_call", "grpc", "grpc_service", "socket", "event", "db", "same_table", "package", "co_change"]);
const NOTES = new Set(["no_deploy_files", "nothing_found", "libraries_not_read"]);

/** The system page's words from the catalog. */
export function useSystemPageCopy(): SystemPageCopy {
  const t = useTranslations("systemMap");
  return useMemo(() => {
    const plain = Object.fromEntries(PLAIN.map((key) => [key, t(key)])) as Pick<SystemPageCopy, PlainKey>;
    const listed = (words: readonly string[]) => words.join(t("listComma"));
    const phrases: Pick<SystemPageCopy, PhraseKey> = {
      routeCallers: (consumer, others) => (others > 0 ? t("routeCallers", { consumer, others }) : t("routeCaller", { consumer })),
      routeProvider: (provider) => t("routeProvider", { provider }),
      routeFile: (ends, file) => t("routeFile", { ends, file }),
      relation: (kind) => t(`relation.${RELATIONS.has(kind) ? kind : "uses"}`),
      ships: (names) => t("ships", { names }),
      notPlaced: (names) => t("notPlaced", { names }),
      ends: (kind) => {
        const of = kind === "event" || kind === "db" ? kind : "calls";
        return [t(`ends.${of}.consumer`), t(`ends.${of}.provider`)];
      },
      kind: (kind) => t(`kind.${KINDS.has(kind) ? kind : "service"}`),
      role: (role) => t(`role.${role}`),
      linkedBy: (role) => t(`linkedBy.${role}`),
      gap: (what, n) => t(`gap.${what}`, { n }),
      gapCounts: (gaps) => t("gapCounts", { gaps: gaps.join(t("gapComma")) }),
      showUnlinked: (n) => t("showUnlinked", { n }),
      bandOutside: (n) => t("bandOutside", { n }),
      bandShared: (n, by) => (by.length ? t("bandSharedBy", { n, roles: listed(by) }) : t("bandShared", { n })),
      bandHidden: (n, by) => (by.length ? t("bandHiddenBy", { n, roles: listed(by) }) : t("bandHidden", { n })),
      bandLoose: (n) => t("bandLoose", { n }),
      traceChange: (name) => t("traceChange", { name }),
      traceRequest: (name) => t("traceRequest", { name }),
      atStep: (n) => t("atStep", { n }),
      traceStep: (at, last) => t("traceStep", { at, last }),
      namesOrHistory: (names) => t("namesOrHistory", { names }),
      note: (code, names) => (NOTES.has(code) ? t(`note.${code}`, { names }) : null),
      notRead: (repo) => t("notRead", { repo }),
      unread: (what, n) => t(`unread.${what}`, { n }),
      reachCount: (n) => t("reachCount", { n }),
      changedTogether: (n) => t("changedTogether", { n }),
      partCount: (n) => t("partCount", { n }),
      partsIn: (system) => t("partsIn", { system }),
      moreNames: (n) => t("moreNames", { n }),
      showAll: (n) => t("showAll", { n }),
      showMore: (n) => t("showMore", { n }),
      usedByCount: (n) => t("usedByCount", { n }),
      usesCount: (n) => t("usesCount", { n }),
      neighbourCount: (links) => t("neighbourCount", { links }),
      systemSize: (parts, repos) => t("systemSize", { parts, repos }),
      inRepo: (repo) => t("inRepo", { repo }),
      provided: (type, n) => t(`provided.${PROVIDED.has(type) ? type : "other"}`, { n }),
      notFound: (names) => t("notFound", { names }),
      nothingRead: (repos) => t("nothingRead", { repos }),
      packagesOnly: (names) => t("packagesOnly", { names }),
      likely: (what) => t("likely", { what }),
      importsFrom: (what) => t("importsFrom", { what }),
      importedBy: (what) => t("importedBy", { what }),
      unmatched: ({ calls, tableReads, outsideHosts }) => {
        const said = calls && tableReads ? t("unmatchedBoth", { calls, reads: tableReads }) : calls ? t("unmatchedCalls", { n: calls }) : t("unmatchedReads", { n: tableReads });
        return outsideHosts ? `${said} ${t("unmatchedOutside", { n: outsideHosts })}` : said;
      },
      publishesTo: (what) => t("publishesTo", { what }),
      readsFrom: (what) => t("readsFrom", { what }),
      usesTables: (what) => t("usesTables", { what }),
      definesTables: (what) => t("definesTables", { what }),
      count: (unit, n) => t(`unit.${UNITS.has(unit) ? unit : "other"}`, { n }),
      impactCount: (n) => t("impactCount", { n }),
      impactListed: (n) => t("impactListed", { n }),
      impactSteps: (n) => t("impactSteps", { n }),
      evidenceMore: (shown, total) => t("evidenceMore", { shown, total }),
      showPart: (name) => t("showPart", { name }),
      announcePart: (name) => t("announcePart", { name }),
    };
    return { ...plain, ...phrases };
  }, [t]);
}
