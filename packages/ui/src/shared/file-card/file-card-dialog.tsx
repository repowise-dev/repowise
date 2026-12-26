"use client";

import { AdaptivePanel } from "../adaptive-panel";
import { SHEET_HEADING_CLASS, SheetHeading } from "../sheet-parts";
import { FileCard } from "./file-card";
import type { FileCardData, FileCardLinks } from "./types";

export interface FileCardDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  data: FileCardData | null;
  links?: FileCardLinks | undefined;
  /** Opens a prompt for this file. When given it is the sheet's main action. */
  onCopyPrompt?: (() => void) | undefined;
}

/** The file card in a side sheet, so the list behind it keeps its place. */
export function FileCardDialog({
  open,
  onOpenChange,
  data,
  links,
  onCopyPrompt,
}: FileCardDialogProps) {
  const cut = data ? data.file_path.lastIndexOf("/") : -1;
  return (
    <AdaptivePanel
      open={open}
      onOpenChange={onOpenChange}
      title={
        data ? (
          <SheetHeading name={data.file_path.slice(cut + 1)} detail={data.file_path.slice(0, cut + 1)} />
        ) : (
          "File"
        )
      }
      titleClassName={SHEET_HEADING_CLASS}
      widthClassName="md:max-w-[680px]"
    >
      {data && (
        <FileCard data={data} links={links} onCopyPrompt={onCopyPrompt} className="px-4 py-4" />
      )}
    </AdaptivePanel>
  );
}
