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
const REASONS = new Set(["no_provider", "external_host", "internal_only", "unlinked", "ambiguous_provider"]);
const PROVIDED = new Set(["http", "grpc", "socket", "topic", "data"]);
const KINDS = new Set(["service", "frontend", "worker", "library", "external", "app", "job", "client", "gateway", "topic", "store", "outside", "unplaced"]);
const RELATIONS = new Set(["publishes", "delivers", "writes", "reads", "uses"]);
const UNITS = new Set(["http", "grpc", "grpc_service", "socket", "event", "db"]);

/** The system page's words from the catalog. */
export function useSystemPageCopy(): SystemPageCopy {
  const t = useTranslations("systemMap");
  return useMemo(() => {
    const plain = Object.fromEntries(PLAIN.map((key) => [key, t(key)])) as Pick<SystemPageCopy, PlainKey>;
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
      importsFrom: (names) => t("importsFrom", { names }),
      importedBy: (names) => t("importedBy", { names }),
      unmatchedReason: (reason, n) => t(`unmatchedReason.${REASONS.has(reason) ? reason : "other"}`, { n }),
      unmatchedCalls: (n, reasons) => t("unmatchedCalls", { n, reasons }),
      publishesTo: (what) => t("publishesTo", { what }),
      readsFrom: (what) => t("readsFrom", { what }),
      usesTables: (what) => t("usesTables", { what }),
      definesTables: (what) => t("definesTables", { what }),
      count: (unit, n, atLeast) => {
        const what = t(`unit.${UNITS.has(unit) ? unit : "other"}`, { n });
        return atLeast ? t("atLeast", { what }) : what;
      },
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
