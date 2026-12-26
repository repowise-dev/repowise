"use client";

import type { SymbolDetailData } from "@repowise-dev/types/symbols";
import { AdaptivePanel } from "../shared/adaptive-panel";
import { ACTION_LINK } from "../shared/link-styles";
import { SHEET_HEADING_CLASS, SheetHeading } from "../shared/sheet-parts";
import { Button } from "../ui/button";
import { SymbolDetailBody } from "./symbol-detail-body";
import { symbolWords } from "./symbol-words";

interface SymbolDrawerProps {
  /** Normalized symbol body data; null closes the sheet. */
  data: SymbolDetailData | null;
  onClose: () => void;
  /** The optional graph/git feeds are streamed in by the wrapper. */
  metricsLoading?: boolean;
  /** The callers request failed. */
  callsFailed?: boolean | undefined;
  /** This symbol's own page: the sheet's main action. */
  pageHref?: string | undefined;
  /** Build an href to a sibling symbol page. */
  symbolHref?: (symbolId: string) => string;
  /** Build an href to the parent file page. */
  fileHref?: (filePath: string) => string;
  onOpenBlastRadius?: () => void;
}

/** One symbol in a side sheet, over the same body as the routed `SymbolPage`. */
export function SymbolDrawer({
  data,
  onClose,
  metricsLoading,
  callsFailed,
  pageHref,
  symbolHref,
  fileHref,
  onOpenBlastRadius,
}: SymbolDrawerProps) {
  const id = data?.identity;
  return (
    <AdaptivePanel
      open={data !== null}
      onOpenChange={(open) => !open && onClose()}
      title={
        id ? <SheetHeading name={id.name} detail={`${id.file_path}:${id.start_line}`} /> : "Symbol"
      }
      titleClassName={SHEET_HEADING_CLASS}
      widthClassName="md:max-w-[680px]"
    >
      {data && id && (
        <div className="space-y-5 px-4 py-4">
          <p className="text-xs text-[var(--color-text-secondary)]">
            {symbolWords({ ...id, fix_count: data.fix_count, fix_last_at: data.fix_last_at })}
          </p>
          {(pageHref || fileHref || onOpenBlastRadius) && (
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs">
              {pageHref && (
                <Button asChild size="sm" variant="outline">
                  <a href={pageHref}>Open symbol page</a>
                </Button>
              )}
              {fileHref && (
                <a href={fileHref(id.file_path)} className={ACTION_LINK}>
                  Open file page
                </a>
              )}
              {onOpenBlastRadius && (
                <button type="button" onClick={onOpenBlastRadius} className={ACTION_LINK}>
                  See what a change reaches
                </button>
              )}
            </div>
          )}
          <SymbolDetailBody
            data={data}
            callsFailed={callsFailed}
            {...(metricsLoading != null ? { metricsLoading } : {})}
            {...(symbolHref ? { symbolHref } : {})}
          />
        </div>
      )}
    </AdaptivePanel>
  );
}
