"use client";

/**
 * One route between two services: the route in mono (linked to the contract
 * when the host routes there), the calling line and the serving line, and the
 * matching rule only when it needs checking or a gateway made it. A package
 * row names its manifest; a co-change row its file pair. Presentation only.
 */

import type { ElementType } from "react";
import type { ServiceLinkEntry } from "@repowise-dev/types/workspace";
import { FilePath } from "../../shared/file-path";
import { parseContractId } from "../contract-facts";
import { linkStrategyCopy, strategyNeedsCheck } from "../link-provenance";
import { routeTitle, type ContractRef } from "./link-evidence";
import { formatNumber } from "../../lib/format";

export interface RouteRowProps {
  row: ServiceLinkEntry;
  /** The words before the consumer's and the provider's file. */
  ends?: readonly [string, string] | undefined;
  contractHref?: ((ref: ContractRef) => string) | undefined;
  LinkComponent?: ElementType | undefined;
}

const MONO = "font-mono text-xs text-[var(--color-text-secondary)]";

/** "GET /carts/{id}": the contract as a reader names it, not its stored id. */
function routeName(contractId: string): string {
  const { method, label } = parseContractId(contractId);
  return method ? `${method === "*" ? "ANY" : method} ${label}` : label;
}

function Title({ row, contractHref, LinkComponent }: RouteRowProps) {
  const l = row.link;
  const title = l ? routeName(l.contract_id) : routeTitle(row);
  if (!l || !contractHref) return <span className="font-mono text-xs [overflow-wrap:anywhere]">{title}</span>;
  const A = LinkComponent ?? "a";
  return (
    <A
      href={contractHref({ contract_id: l.contract_id, repo: l.provider_repo, file_path: l.provider_file })}
      className="font-mono text-xs text-[var(--color-accent-primary)] hover:underline [overflow-wrap:anywhere]"
    >
      {title}
    </A>
  );
}

/** The matching rule, named only when the reader should check it or a gateway made the link. */
function StrategyNote({ strategy }: { strategy: string | null | undefined }) {
  if (!strategyNeedsCheck(strategy) && strategy !== "gateway_route") return null;
  const copy = linkStrategyCopy(strategy);
  return copy ? (
    <span className="text-xs text-[var(--color-text-secondary)]" title={copy.meaning}>
      {copy.label}
    </span>
  ) : null;
}

function Evidence({ row, ends = ["called from", "served by"] }: Pick<RouteRowProps, "row" | "ends">) {
  const l = row.link;
  if (l) {
    return (
      <>
        <span className={MONO}>
          {ends[0]} <FilePath path={`${l.consumer_repo}/${l.consumer_file}`} line={row.consumer_line} mode="full" />
        </span>
        <span className={MONO}>
          {ends[1]} <FilePath path={`${l.provider_repo}/${l.provider_file}`} line={row.provider_line} mode="full" />
        </span>
        <StrategyNote strategy={l.strategy} />
      </>
    );
  }
  const d = row.package_dep;
  if (d) {
    return (
      <span className={MONO}>
        declared in <FilePath path={`${d.source_repo}/${d.source_manifest}`} mode="full" />
      </span>
    );
  }
  const c = row.co_change;
  if (c) {
    return (
      <span className="text-xs tabular-nums text-[var(--color-text-secondary)]">
        changed together {formatNumber(c.frequency)} {c.frequency === 1 ? "time" : "times"}
      </span>
    );
  }
  return null;
}

export function RouteRow(props: RouteRowProps) {
  return (
    <li className="flex flex-col gap-0.5 py-2">
      <Title {...props} />
      <Evidence row={props.row} ends={props.ends} />
    </li>
  );
}
