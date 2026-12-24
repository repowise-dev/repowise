"use client";

import { useEffect, useState } from "react";
import type { CrossRepoBlastRadius } from "@repowise-dev/types/workspace";

/** The host's blast radius of one part, over dependencies only. */
export type LoadImpact = (part: string) => Promise<CrossRepoBlastRadius>;

export type Impact = "loading" | "failed" | CrossRepoBlastRadius;

/** What a change to `part` can affect; a reply for an earlier part is dropped. */
export function useImpact(load: LoadImpact | undefined, part: string): Impact {
  const [state, setState] = useState<{ part: string; impact: Impact } | null>(null);
  useEffect(() => {
    if (!load) return;
    let cancelled = false;
    load(part).then(
      (impact) => !cancelled && setState({ part, impact }),
      () => !cancelled && setState({ part, impact: "failed" }),
    );
    return () => {
      cancelled = true;
    };
  }, [load, part]);
  if (!load) return "failed";
  return state?.part === part ? state.impact : "loading";
}
