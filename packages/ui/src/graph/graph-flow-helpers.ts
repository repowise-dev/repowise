/** Both directed edge keys of every hop of a path, in Sigma's `source→target` convention. */
export function traceToEdgeKeys(nodes: readonly string[]): Set<string> {
  const edgeKeys = new Set<string>();
  for (let i = 0; i < nodes.length - 1; i++) {
    edgeKeys.add(`${nodes[i]}→${nodes[i + 1]}`);
    edgeKeys.add(`${nodes[i + 1]}→${nodes[i]}`);
  }
  return edgeKeys;
}
