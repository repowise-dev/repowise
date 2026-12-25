"use client";

/**
 * The review block's quiet pieces: the change's size, folded under Details,
 * and the list of what the review could not check. Props only; the words
 * come from `change-review-model`.
 */

import type { ChangeRiskBlock } from "@repowise-dev/types/blast-radius";
import { CollapsibleSection } from "../shared/collapsible-section";
import { riskLede, type Lane } from "./change-review-model";

/**
 * The size of the change, ranked against this repo's own commits, then what
 * drove it and the scale. Folded and last: it ranks the diff's size and
 * spread, which is not what to do about the change.
 */
export function ChangeSize({ risk }: { risk: ChangeRiskBlock }) {
  const lede = riskLede(risk);
  return (
    <CollapsibleSection title="Change size" hint={lede.short}>
      <div className="space-y-1 text-xs">
        <p className="text-[var(--color-text-secondary)]">
          {lede.sentence}
          {lede.drivers && <> {lede.drivers}</>}
        </p>
        <p className="text-[var(--color-text-tertiary)]">{lede.detail}</p>
      </div>
    </CollapsibleSection>
  );
}

/**
 * What the review could not check, one line each, in words. Nothing renders
 * when every lane measured: a clean lane is not news.
 */
export function NotChecked({ lanes }: { lanes: Lane[] }) {
  if (lanes.length === 0) return null;
  return (
    <section className="space-y-2" aria-labelledby="review-not-checked">
      <h3 id="review-not-checked" className="text-[15px] font-medium text-[var(--color-text-primary)]">
        Not checked
      </h3>
      <ul className="space-y-1 text-xs">
        {lanes.map((lane) => (
          <li key={lane.key} className="flex flex-wrap gap-x-1.5">
            <span className="text-[var(--color-text-secondary)]">
              {lane.name}: {lane.state}
            </span>
            {lane.reason && <span className="text-[var(--color-text-tertiary)]">({lane.reason})</span>}
          </li>
        ))}
      </ul>
    </section>
  );
}
