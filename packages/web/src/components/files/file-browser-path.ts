/** Next prefixes router navigation, but not native anchors or history writes. */
export function fileBrowserPath(path: string): string {
  return (process.env.__NEXT_ROUTER_BASEPATH || "") + path;
}
