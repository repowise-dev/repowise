/**
 * Packages of one repository that name each other in a manifest. That is what
 * the manifest says, not a use that was seen, so a change does not follow it.
 * An older server sends no list, and then nothing is said about it. Pure.
 */

import type { PackageDeclaration, SystemGraph } from "@repowise-dev/types/workspace";
import type { SystemLink, SystemPart, SystemView } from "./system-view";

export interface DeclaredPackage {
  name: string;
  /** Empty for the root of the repository. */
  folder: string;
  /** The part it is on this map, when it is one. */
  part: string | null;
}

export interface Declarations {
  /** Direct ones only. */
  declares: DeclaredPackage[];
  declaredBy: DeclaredPackage[];
  repo: string;
  /** The manifests that build the part. */
  manifests: string[];
}

/** The parts of one end: several programs can run the code of one service. */
function partsAt({ byId, byService }: SystemView, node: string | null, service: string): readonly SystemPart[] {
  const own = node === null ? undefined : byId.get(node);
  return own ? [own] : (byService.get(service) ?? []);
}

function linkOf(d: PackageDeclaration, user: string, provider: string): SystemLink {
  const id = `${user}->${provider}:declares`;
  return {
    ...{ id, user, provider, role: "packages", from: user, to: provider, arrows: "to" },
    facts: [
      {
        ...{ id, unit: "package", count: 1, atLeast: false, weight: 1, likely: false, declared: true },
        evidence: { rows: [{ repo: d.repo, file: d.manifest, line: null, says: d.target_package }], total: 1 },
      },
    ],
  };
}

/** The view with its declared packages: a line where both ends are on the map, and the lists of each part. */
export function withDeclared(view: SystemView, { declared_packages: rows }: Pick<SystemGraph, "declared_packages">): SystemView {
  if (!rows?.length) return view;
  const declared = new Map<string, Declarations>();
  const links = new Map<string, SystemLink>();
  const at = (id: string, repo: string) => {
    const known = declared.get(id) ?? { declares: [], declaredBy: [], repo, manifests: [] };
    declared.set(id, known);
    return known;
  };
  for (const d of rows) {
    const [users, providers] = [partsAt(view, d.source, d.source_service), partsAt(view, d.target, d.target_service)];
    const [user, provider] = [users[0], providers[0]];
    if (user && user === provider) continue;
    for (const { id } of users) {
      const own = at(id, d.repo);
      own.declares.push({ name: d.target_package, folder: d.target_folder, part: provider?.id ?? null });
      if (!own.manifests.includes(d.manifest)) own.manifests.push(d.manifest);
    }
    for (const { id } of providers) at(id, d.repo).declaredBy.push({ name: d.source_package, folder: d.source_folder, part: user?.id ?? null });
    if (user && provider) {
      const link = linkOf(d, user.id, provider.id);
      links.set(link.id, link);
    }
  }
  return { ...view, declared, others: [...view.others, ...links.values()] };
}
