"use client";

import Link from "next/link";
import { useMemo } from "react";
import { useFormatter, useTranslations } from "next-intl";
import {
  connectionsOf,
  dependencyLinks,
  mostDependedOn,
  type RepoConnection,
  type RepoLink,
} from "@repowise-dev/ui/workspace/repo-links";
import { PICTURE_CAP, RepoPicture } from "@repowise-dev/ui/workspace/repo-picture";
import { INK_LINK, NAME_LINK } from "@repowise-dev/ui/workspace/page-section";
import { repoHref, type RepoIds } from "./work-items";

const SYSTEM_MAP = "/workspace/system-map";
/** Names a sentence lists before it counts the rest. */
const NAMES = 3;
/** Rows in the list of what most repositories depend on. */
const DEPENDED_ON = 5;

/** The workspace's dependency links, and one repository's in words. */
export function useConnections(links: readonly RepoLink[], repos: readonly string[]) {
  const t = useTranslations("views.workspace.connect");
  const format = useFormatter();
  const kept = useMemo(() => dependencyLinks(links, repos), [links, repos]);
  const names = (list: string[]) =>
    format.list(
      list.length > NAMES + 1
        ? [...list.slice(0, NAMES), t("andMore", { count: list.length - NAMES })]
        : list,
    );
  const say = ({ way, direction, repos: list }: RepoConnection): string => {
    const values = { names: names(list) };
    if (way === "events") return t("eventsWith", values);
    if (way === "data") return t("dataWith", values);
    if (way === "calls") {
      return direction === "out" ? t("callsOut", values) : direction === "in" ? t("callsIn", values) : t("callsBoth", values);
    }
    return direction === "out" ? t("usesOut", values) : direction === "in" ? t("usesIn", values) : t("usesBoth", values);
  };
  /** "Called by web, uses core"; null with no connection. */
  const line = (repo: string): string | null => {
    const text = connectionsOf(repo, kept).map(say).join(t("join"));
    return text ? text[0]!.toUpperCase() + text.slice(1) : null;
  };
  /** What a repository depends on, for a sentence about it; null when it depends on none. */
  const does = (repo: string): string | null => {
    const out = connectionsOf(repo, kept).filter((c) => c.direction !== "in");
    return out.length ? format.list(out.map(say)) : null;
  };
  return { links: kept, line, does };
}

export type Connections = ReturnType<typeof useConnections>;

/** The repositories that depend on another, most connected first. */
export function dependents(connections: Connections, repos: readonly string[]): string[] {
  const weight = (r: string) => connections.links.filter((l) => l.source === r).length;
  return repos.filter((r) => weight(r) > 0).sort((a, b) => weight(b) - weight(a));
}

/**
 * How the repositories connect, with the way to the full map: a picture while it
 * can draw every connected one, else the ones most others depend on.
 */
export function ConnectionsPicture({
  connections,
  repos,
  ids,
  linkClass = `${INK_LINK} text-[13px]`,
}: {
  connections: Connections;
  repos: readonly string[];
  ids: RepoIds;
  /** The look of the way to the full map. */
  linkClass?: string;
}) {
  const t = useTranslations("views.workspace");
  const { links, does } = connections;
  if (links.length === 0) return null;
  const linked = new Set(links.flatMap((l) => [l.source, l.target]));
  const alone = repos.filter((r) => !linked.has(r));
  const mapLink = (
    <Link href={SYSTEM_MAP} className={`${linkClass} print:hidden`}>
      {t("openMap")}
    </Link>
  );
  if (linked.size > PICTURE_CAP) {
    const most = mostDependedOn(links).slice(0, DEPENDED_ON);
    return (
      <div className="flex w-full flex-col items-start gap-3">
        {most.length > 0 && (
          <div className="w-full text-xs text-[var(--color-text-tertiary)]">
            <h2 className="m-0 border-b border-[var(--color-border-default)] pb-2 text-xs font-normal">
              {t("connect.dependedOn")}
            </h2>
            <ul className="m-0 list-none divide-y divide-[var(--color-border-default)] p-0">
              {most.map(({ repo, by }) => {
                const href = repoHref(ids, repo);
                return (
                  <li key={repo} className="flex flex-wrap items-baseline justify-between gap-x-4 py-2">
                    <span className="text-sm text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
                      {href ? (
                        <Link href={href} className={NAME_LINK}>
                          {repo}
                        </Link>
                      ) : (
                        repo
                      )}
                    </span>
                    <Link href={mapHref(repo)} className={NAME_LINK}>
                      {t("connect.usedBy", { count: by })}
                    </Link>
                  </li>
                );
              })}
            </ul>
          </div>
        )}
        {mapLink}
      </div>
    );
  }
  return (
    <div className="flex w-full flex-col items-center gap-2.5">
      <RepoPicture
        links={links}
        hrefFor={(alias) => repoHref(ids, alias)}
        LinkComponent={Link}
        copy={{
          label: t("connect.picture", {
            connections: dependents(connections, repos)
              .map((r) => `${r} ${does(r)}.`)
              .join(" "),
          }),
          line: ({ way, count }) =>
            way === "calls"
              ? t("connect.calls", { count })
              : way === "events"
                ? t("connect.events", { count })
                : way === "data"
                  ? t("connect.data")
                  : t("connect.uses", { count }),
        }}
      />
      {alone.length > 0 && alone.length <= PICTURE_CAP && (
        <p className="max-w-[46ch] text-center text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
          {t.rich("connect.alone", {
            names: () =>
              alone.map((alias, i) => (
                <span key={alias}>
                  {i > 0 && ", "}
                  {repoHref(ids, alias) ? (
                    <Link href={repoHref(ids, alias)!} className={NAME_LINK}>
                      {alias}
                    </Link>
                  ) : (
                    alias
                  )}
                </span>
              )),
          })}
        </p>
      )}
      {mapLink}
    </div>
  );
}

/** The system map opened on one repository. */
export function mapHref(alias: string): string {
  return `${SYSTEM_MAP}?node=${encodeURIComponent(alias)}`;
}
