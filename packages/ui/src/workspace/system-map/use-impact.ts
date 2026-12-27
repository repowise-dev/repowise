"use client";

import { useEffect, useState } from "react";
import type { CrossRepoBlastRadius } from "@repowise-dev/types/workspace";

/** The host's blast radius of one part, over dependencies only. */
export type LoadImpact = (part: string) => Promise<CrossRepoBlastRadius>;

/** `none`: the part has no service of its own to ask about, or the host has no way to ask. */
export type Impact = "loading" | "failed" | "none" | CrossRepoBlastRadius;

/** What a change to `part` can affect; a reply for an earlier part is dropped. */
export function useImpact(load: LoadImpact | undefined, part: string | null): Impact {
  const [state, setState] = useState<{ part: string; impact: Impact } | null>(null);
  useEffect(() => {
    if (!load || part === null) return;
    let cancelled = false;
    load(part).then(
      (impact) => !cancelled && setState({ part, impact }),
      () => !cancelled && setState({ part, impact: "failed" }),
    );
    return () => {
      cancelled = true;
    };
  }, [load, part]);
  if (part === null || !load) return "none";
  return state?.part === part ? state.impact : "loading";
}
