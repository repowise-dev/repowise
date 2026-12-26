import * as React from "react";
import type { FileDetailResponse } from "@repowise-dev/types/files";
import { formatLOC } from "../lib/format";

/** One thing worth knowing about a file, as a plain grey word with its reason on hover. */
export function FileMark({
  children,
  title,
}: {
  children: React.ReactNode;
  title?: string | undefined;
}) {
  return <span {...(title ? { title } : {})}>{children}</span>;
}

/** Marks on one line, a middle dot between them. Renders nothing for an empty row. */
export function FileMarkRow({ children }: { children: React.ReactNode }) {
  const marks = React.Children.toArray(children);
  if (marks.length === 0) return null;
  return (
    <p className="text-xs text-[var(--color-text-secondary)]">
      {marks.map((mark, i) => (
        <React.Fragment key={i}>
          {i > 0 && <span aria-hidden> · </span>}
          {mark}
        </React.Fragment>
      ))}
    </p>
  );
}

/** The header's marker row. Renders nothing for a file with nothing to report. */
export function FileMarks({ data }: { data: FileDetailResponse }) {
  const deadLines = data.dead_code.reduce((s, f) => s + (f.lines ?? 0), 0);
  const freshness = data.wiki_page?.freshness_status;
  const docStale = freshness === "stale" || freshness === "outdated";

  const marks: React.ReactNode[] = [];
  if (data.graph?.is_entry_point) {
    marks.push(
      <FileMark key="entry" title="Something outside the repository calls into this file.">
        Entry point
      </FileMark>,
    );
  }
  if (data.git?.is_hotspot) {
    marks.push(
      <FileMark key="hotspot" title="High churn against high complexity, from full git history.">
        Hotspot
      </FileMark>,
    );
  }
  if (data.dead_code.length > 0) {
    marks.push(
      <FileMark key="dead" title="Symbols the dead-code pass found no reachable caller for.">
        {data.dead_code.length} unreachable, {formatLOC(deadLines)} lines
      </FileMark>,
    );
  }
  if (docStale) {
    marks.push(
      <FileMark key="doc" title="The file has changed since its documentation page was written.">
        Doc {freshness}
      </FileMark>,
    );
  }

  return <FileMarkRow>{marks}</FileMarkRow>;
}
