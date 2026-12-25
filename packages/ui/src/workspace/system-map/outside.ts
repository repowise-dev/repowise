/**
 * Outside systems of a run view, one entry per company: `api.acme.com` and
 * `auth.acme.com` are one, two sites on a shared host are not. A host this
 * cannot place for sure keeps its own entry. Pure.
 */

import type { RunEdge, RunNode, RunView } from "@repowise-dev/types/workspace";

/** Names a company gives its own parts. Any other name may be a customer's or a service's, so it is kept. */
const OWN_PARTS = new Set(
  "www api apis rest graphql auth auth0 oauth oauth2 login sso id identity account accounts app apps web cdn static assets files upload uploads hooks webhook webhooks gateway secure".split(" "),
);
/** Domains that carry many owners, or many services of one owner, even under the names above. */
const SHARED = new Set(
  (
    "googleapis.com googleusercontent.com run.app web.app firebaseapp.com appspot.com amazonaws.com cloudfront.net awsapprunner.com azure.com azurewebsites.net windows.net " +
    "github.io gitlab.io githubusercontent.com vercel.app netlify.app herokuapp.com pages.dev workers.dev onrender.com fly.dev railway.app render.com ngrok.io ngrok.app supabase.co myshopify.com"
  ).split(" "),
);
/** Second labels that are part of a country's suffix: `acme.co.uk`. */
const COUNTRY_SECOND = new Set(["co", "com", "net", "org", "gov", "ac", "edu"]);

/** The domain a host is listed under, or the host itself when that is not sure. */
export function companyOf(host: string): string {
  const labels = host.toLowerCase().split(".");
  const country = labels.length > 2 && labels.at(-1)!.length === 2 && COUNTRY_SECOND.has(labels.at(-2)!);
  const at = labels.length - (country ? 3 : 2);
  const domain = labels.slice(Math.max(at, 0)).join(".");
  return !SHARED.has(domain) && labels.slice(0, Math.max(at, 0)).every((l) => OWN_PARTS.has(l)) ? domain : host;
}

export interface OutsideHost {
  id: string;
  name: string;
}

const isHost = (n: RunNode) => n.kind === "outside" && n.detail["host"] === n.name;

/** Edges between other ends; those that become the same connection are one, with the evidence of all. */
export function moveEdges(edges: readonly RunEdge[], ends: (id: string) => string | null): RunEdge[] {
  const out = new Map<string, RunEdge>();
  for (const edge of edges) {
    const [source, target] = [ends(edge.source), ends(edge.target)];
    if (source === null || target === null) continue;
    const moved = source !== edge.source || target !== edge.target;
    const key = moved ? [source, target, edge.kind, edge.protocol, edge.level].join("\u0000") : edge.id;
    const same = out.get(key);
    out.set(key, {
      ...(same ?? edge),
      source,
      target,
      count: (same?.count ?? 0) + edge.count,
      evidence: [...(same?.evidence ?? []), ...edge.evidence],
      evidence_total: (same?.evidence_total ?? 0) + edge.evidence_total,
    });
  }
  return [...out.values()];
}

/** The run view with the hosts of one company as one node, and the hosts each such node stands for. */
export function groupOutside(run: RunView): { run: RunView; hosts: ReadonlyMap<string, OutsideHost[]> } {
  const groups = new Map<string, RunNode[]>();
  for (const n of run.nodes) if (isHost(n)) groups.set(companyOf(n.name), [...(groups.get(companyOf(n.name)) ?? []), n]);
  const hosts = new Map<string, OutsideHost[]>();
  const into = new Map<string, string>();
  const merged: RunNode[] = [];
  for (const [company, nodes] of groups) {
    if (nodes.length < 2) continue;
    const id = `outside:${company}`;
    nodes.forEach((n) => into.set(n.id, id));
    hosts.set(id, nodes.map(({ id, name }) => ({ id, name })).sort((a, b) => (a.name < b.name ? -1 : 1)));
    merged.push({
      ...nodes[0]!,
      id,
      name: company,
      detail: {},
      repos: [...new Set(nodes.flatMap((n) => n.repos))],
      evidence: nodes.flatMap((n) => n.evidence),
      evidence_total: nodes.reduce((sum, n) => sum + n.evidence_total, 0),
    });
  }
  if (!merged.length) return { run, hosts };
  return {
    run: { ...run, nodes: [...run.nodes.filter((n) => !into.has(n.id)), ...merged], edges: moveEdges(run.edges, (id) => into.get(id) ?? id) },
    hosts,
  };
}
