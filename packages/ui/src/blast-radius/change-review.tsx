"use client";

import type { ChangeRiskBlock } from "@repowise-dev/types/blast-radius";
import { Fold } from "./review-parts";
import { riskLede } from "./change-review-model";

/**
 * The size of the change, ranked against this repo's own commits, then what
 * drove it and the scale. Folded and last: it ranks the diff's size and
 * spread, which is not what to do about the change.
 */
export function ChangeSize({ risk }: { risk: ChangeRiskBlock }) {
  const lede = riskLede(risk);
  return (
    <Fold title="Change size" hint={lede.short}>
      <div className="space-y-1 text-xs leading-[1.6]">
        <p className="text-[var(--color-text-secondary)]">
          {lede.sentence}
          {lede.drivers && <> {lede.drivers}</>}
        </p>
        <p className="text-[var(--color-text-tertiary)]">{lede.detail}</p>
      </div>
    </Fold>
  );
}
