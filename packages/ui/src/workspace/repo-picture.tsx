import { useId, type ElementType } from "react";
import { FolderGit2 } from "lucide-react";

import { cn } from "../lib/cn";
import { layoutPicture, NODE_R, type PictureLine } from "./repo-picture-layout";
import type { RepoLink } from "./repo-links";

export { PICTURE_CAP, leftOut } from "./repo-picture-layout";

export interface RepoPictureCopy {
  /** Read out in place of the drawing. */
  label: string;
  /** The few words on a line, e.g. "396 calls". */
  line: (line: Pick<PictureLine, "way" | "count">) => string;
}

/**
 * How a workspace's repositories connect: a circle each and one line per
 * pair, pointing at what is depended on. The most connected ones only; the
 * system map has the rest. `links` must come from `dependencyLinks`.
 */
export function RepoPicture({
  links,
  hrefFor,
  copy,
  LinkComponent,
  className,
}: {
  links: readonly RepoLink[];
  hrefFor: (repo: string) => string | null;
  copy: RepoPictureCopy;
  LinkComponent?: ElementType | undefined;
  className?: string;
}) {
  const arrow = useId();
  const { width, height, nodes, lines } = layoutPicture(links, copy.line);
  const Link = LinkComponent ?? "a";
  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      role="group"
      aria-label={copy.label}
      className={cn("block h-auto w-full", className)}
      style={{ maxWidth: width }}
    >
      <defs>
        <marker
          id={arrow}
          viewBox="0 0 8 8"
          refX="6"
          refY="4"
          markerWidth="8"
          markerHeight="8"
          markerUnits="userSpaceOnUse"
          orient="auto-start-reverse"
        >
          <path d="M0 0 8 4 0 8z" fill="var(--color-text-tertiary)" />
        </marker>
      </defs>
      {lines.map((l) => (
        <path
          key={`${l.from} ${l.to}`}
          aria-hidden
          d={l.path}
          fill="none"
          stroke="var(--color-text-tertiary)"
          strokeWidth="1.5"
          // A shared database has no direction.
          markerEnd={l.way === "data" ? undefined : `url(#${arrow})`}
          markerStart={l.both && l.way !== "data" ? `url(#${arrow})` : undefined}
        />
      ))}
      {/* After every line, so none runs through the words. */}
      {lines.map(
        (l) =>
          l.label && (
            <text
              key={`${l.from} ${l.to}`}
              aria-hidden
              x={l.label.x}
              y={l.label.y}
              textAnchor="middle"
              fontSize="11.5"
              fill="var(--color-text-secondary)"
              // The page's own ground, so the line stops at the words.
              stroke="var(--color-bg-root)"
              strokeWidth="6"
              strokeLinejoin="round"
              paintOrder="stroke"
            >
              {copy.line(l)}
            </text>
          ),
      )}
      {nodes.map((n) => {
        const href = hrefFor(n.id);
        const body = (
          <>
            <circle
              cx={n.x}
              cy={n.y}
              r={NODE_R}
              fill="var(--color-bg-root)"
              stroke="var(--color-text-secondary)"
              strokeWidth="1.5"
              className={cn(
                href &&
                  "group-hover/node:stroke-[var(--color-text-primary)] group-focus-visible/node:stroke-[var(--color-focus-ring)] group-focus-visible/node:[stroke-width:3]",
              )}
            />
            <FolderGit2
              aria-hidden
              x={n.x - 9}
              y={n.y - 9}
              width={18}
              height={18}
              strokeWidth={1.75}
              color="var(--color-text-primary)"
            />
            <text textAnchor={n.text.anchor} fontSize="13" fontWeight="600" fill="var(--color-text-primary)">
              {n.lines.map((line, i) => (
                <tspan key={i} x={n.text.x} y={n.text.y + i * 15}>
                  {line}
                </tspan>
              ))}
            </text>
          </>
        );
        return href ? (
          <Link key={n.id} href={href} aria-label={n.id} className="group/node outline-none">
            {body}
          </Link>
        ) : (
          <g key={n.id}>{body}</g>
        );
      })}
    </svg>
  );
}
