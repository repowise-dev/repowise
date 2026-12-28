import * as React from "react";
import { Breadcrumb, type BreadcrumbSegment } from "../breadcrumb";
import { SlashBreaks } from "../file-path";

export type EntityEyebrow = "FILE" | "SYMBOL" | "MODULE";

export interface EntityHeaderProps {
  eyebrow: EntityEyebrow;
  /** For a host whose shell draws no breadcrumb of its own. */
  breadcrumb?: BreadcrumbSegment[] | undefined;
  /** The name the page is about, in full. */
  identity: React.ReactNode;
  /** Page-level links and actions, across from the eyebrow. */
  actions?: React.ReactNode;
  LinkComponent?: React.ElementType | undefined;
}

/** The opening shared by the file, symbol and module pages: what it is, its name, the ways out. */
export function EntityHeader({
  eyebrow,
  breadcrumb,
  identity,
  actions,
  LinkComponent,
}: EntityHeaderProps) {
  return (
    <div>
      {breadcrumb && breadcrumb.length > 0 && (
        <div className="mb-3">
          <Breadcrumb segments={breadcrumb} {...(LinkComponent ? { LinkComponent } : {})} />
        </div>
      )}
      <div className="flex items-baseline justify-between gap-4">
        <p className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
          {eyebrow}
        </p>
        {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
      </div>
      <h1 className="mt-2 font-mono text-xl font-semibold tracking-tight text-[var(--color-text-primary)] [overflow-wrap:anywhere] sm:text-2xl">
        {identity}
      </h1>
    </div>
  );
}

/** A path as a page's name: the folders quieter than the last segment, nothing cut. */
export function PathIdentity({ path }: { path: string }) {
  const cut = path.lastIndexOf("/") + 1;
  return (
    <>
      {cut > 0 && (
        <span className="font-normal text-[var(--color-text-tertiary)]">
          <SlashBreaks text={path.slice(0, cut)} />
        </span>
      )}
      {path.slice(cut)}
    </>
  );
}
