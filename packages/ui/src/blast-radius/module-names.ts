/**
 * A file's module, the one rule the review page uses, and the short names the
 * page shows. The id is made of real folders, so two packages never share one;
 * only the label is short.
 *
 * A path heuristic, deliberately: it reads the common monorepo, `src/` and
 * Maven/Gradle layouts with no index field.
 */

const CONTAINERS = new Set(["packages", "apps", "libs", "services", "crates", "modules", "plugins"]);
const TOP = " (top)";

/** A JVM source root: `services/api/src/main/java`, then the package folders under it. */
const JVM_ROOT = /^((?:.+\/)?)src\/(?:main|test)\/(?:java|kotlin|scala|groovy)(?:\/(.+))?$/;

/**
 * The package, then the first folder under its source root:
 * `packages/server/src/repowise/server/mcp_server/x.py` is
 * `packages/server/mcp_server`, and a file at the package's root is
 * `packages/server (top)`. A JVM file's module is its package folder.
 */
export function moduleOf(path: string): string {
  const folder = path.split("/").slice(0, -1).join("/");
  if (!folder) return "(root)";
  const jvm = JVM_ROOT.exec(folder);
  if (jvm) return jvm[2] ? folder : `${folder}${TOP}`;
  const dirs = folder.split("/");
  const depth = CONTAINERS.has(dirs[0]!) && dirs.length > 1 ? 2 : 1;
  const pkg = dirs[depth - 1]!;
  let rest = dirs.slice(depth);
  if (rest[0] === "src" || rest[0] === "lib") rest = rest.slice(1);
  // A namespace or import root that repeats the package's name (`repowise/server`,
  // `server`) is the package itself, not a folder in it.
  const own = rest.slice(0, 3).indexOf(pkg);
  if (own >= 0) rest = rest.slice(own + 1);
  const root = dirs.slice(0, depth).join("/");
  return rest.length > 0 ? `${root}/${rest[0]}` : `${root}${TOP}`;
}

/** The folders every one of *paths* starts with, always leaving each its last one. */
function sharedDepth(paths: string[][]): number {
  const most = Math.min(...paths.map((p) => p.length - 1));
  let n = 0;
  while (n < most && paths.every((p) => p[n] === paths[0]![n])) n += 1;
  return n;
}

const packageFolders = (id: string) => (id.endsWith(TOP) ? undefined : JVM_ROOT.exec(id)?.[2]?.split("/"));

function shortName(id: string, shared: number): string {
  const folders = packageFolders(id);
  if (folders) {
    const project = JVM_ROOT.exec(id)![1]!.split("/").at(-2);
    return [...(project ? [project] : []), ...folders.slice(shared)].join("/");
  }
  const parts = id.split("/");
  return parts.length > 1 && CONTAINERS.has(parts[0]!) ? parts.slice(1).join("/") : id;
}

/**
 * The name shown for each of *ids*: without the folder that holds the packages
 * (`server/mcp_server`), and for JVM code without the package folders they all
 * share (`orders`). Two that would read the same keep their whole path.
 */
export function moduleLabels(ids: Iterable<string>): Map<string, string> {
  const all = [...new Set(ids)];
  const jvm = all.map(packageFolders).filter((f) => f !== undefined);
  const shared = jvm.length > 0 ? sharedDepth(jvm) : 0;
  const short = new Map(all.map((id) => [id, shortName(id, shared)]));
  const uses = new Map<string, number>();
  for (const name of short.values()) uses.set(name, (uses.get(name) ?? 0) + 1);
  return new Map(all.map((id) => [id, uses.get(short.get(id)!)! > 1 ? id : short.get(id)!]));
}
