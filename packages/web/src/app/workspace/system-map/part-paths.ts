/** The architecture page of a repository, opened on the folder a part lives in. */
export function architecturePath(base: string, folder: string | null): string {
  return folder ? `${base}/architecture?view=files&module=${encodeURIComponent(folder)}` : `${base}/architecture`;
}
