import { Fragment, type ReactNode } from "react";

import { SlashBreaks } from "./file-path";

/** Split a text on backticks so paths, names and symbols set in mono. A path wraps at its slashes first. */
export function withInlineCode(text: string): ReactNode {
  return text.split("`").map((part, i) =>
    i % 2 === 1 ? (
      <code key={i} className="font-mono text-[0.85em] [overflow-wrap:anywhere]">
        <SlashBreaks text={part} />
      </code>
    ) : (
      <Fragment key={i}>{part}</Fragment>
    ),
  );
}
