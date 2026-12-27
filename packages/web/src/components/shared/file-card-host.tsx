"use client";

import { useState, useCallback } from "react";
import { FileCardDialog } from "@repowise-dev/ui/shared/file-card";
import {
  docsPagePath,
  fileEntityPath,
  filePageId,
} from "@repowise-dev/ui/shared/entity";
import type { FileCardData, FileCardLinks } from "@repowise-dev/ui/shared/file-card";
import { reviewHref } from "@/lib/changes";

interface ShownFile {
  data: FileCardData;
  onCopyPrompt?: (() => void) | undefined;
}

function repoLinks(repoId: string, path: string): FileCardLinks {
  const base = `/repos/${repoId}`;
  const encoded = encodeURIComponent(path);
  return {
    file: fileEntityPath(base, path),
    graph: `${base}/architecture?view=files&node=${encoded}`,
    // Keyed by the wiki page id: the docs surface reads no `?file=`.
    docs: docsPagePath(base, filePageId(path)),
    symbols: `${base}/architecture?view=symbols&q=${encoded}`,
    blastRadius: reviewHref(repoId, { file: [path] }),
    deadCode: `${base}/code-health?tab=dead-code`,
    decisions: `${base}/decisions?file=${encoded}`,
  };
}

/**
 * Stateful host for `FileCardDialog`. A page with a list of files calls
 * `showFile(data)` to open the card, with a prompt callback when it has one.
 */
export function useFileCardHost(repoId: string) {
  const [open, setOpen] = useState(false);
  const [file, setFile] = useState<ShownFile | null>(null);

  const showFile = useCallback((data: FileCardData, onCopyPrompt?: () => void) => {
    setFile({ data, onCopyPrompt });
    setOpen(true);
  }, []);

  const dialog = (
    <FileCardDialog
      open={open}
      onOpenChange={setOpen}
      data={file?.data ?? null}
      links={file ? repoLinks(repoId, file.data.file_path) : undefined}
      onCopyPrompt={file?.onCopyPrompt}
    />
  );

  return { showFile, dialog };
}
