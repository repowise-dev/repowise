/**
 * The path line under a repository on the workspace page.
 *
 * Workspace config stores each repo's path relative to the workspace root, so
 * the repo that is the root itself comes through as ".". A lone dot tells the
 * reader nothing; the root's folder name says where that repo lives. Every
 * other path is shown as stored.
 */
export function workspaceRepoPath(path: string, workspaceRoot: string | null): string {
  if (path !== ".") return path;
  const folder = workspaceRoot?.split(/[\\/]/).filter(Boolean).pop();
  return folder ?? path;
}
