"use client";

import { useSettingsCopy } from "@repowise-dev/ui/settings/settings-copy";

import { useEffect, useState, type ReactNode } from "react";
import { HostedNudge, type HostedNudgeProps } from "@repowise-dev/ui/shared/hosted-nudge";
import { config } from "@/lib/config";
import { NUDGES, hostedLink, pickNudge, type Nudge, type NudgeId } from "@/lib/hosted";
import { useHostedIdentity } from "@/lib/hooks/use-hosted-identity";
import { PublishItFree } from "./publish";

interface Props {
  /** Tips whose moment applies here, most specific first. A page mounts one
   *  slot, so it shows at most one tip. */
  candidates: readonly (NudgeId | false | null | undefined)[];
  /** The repo the page is about; without one the action is the CLI command. */
  repoId?: string;
  /** The tip's sentence in the page's language; the English one otherwise. */
  text?: string;
  /** Replaces the "Publish it free" step; `null` shows none. */
  action?: ReactNode;
  tone?: HostedNudgeProps["tone"];
  className?: string;
}

/** The one tip whose moment applies here, or none (`pickNudge`, read after mount). */
export function useNudgeId(
  candidates: readonly (NudgeId | false | null | undefined)[],
): NudgeId | null {
  const { identity } = useHostedIdentity();
  // Off until read after mount, so SSR and the first client render agree.
  const [tipsShown, setTipsShown] = useState(false);
  useEffect(() => setTipsShown(!config.getHostedTipsHidden()), []);
  return pickNudge(candidates, identity, tipsShown);
}

export function HostedNudgeSlot({ candidates, repoId, text, action, tone, className }: Props) {
  const id = useNudgeId(candidates);
  const copy = useSettingsCopy();
  if (!id) return null;
  const nudge: Nudge = NUDGES[id];

  return (
    <HostedNudge
      id={id}
      text={text ?? copy(`general.${id}`, nudge.text)}
      href={nudge.href ?? hostedLink(nudge.surface, nudge.moment)}
      tone={tone}
      className={className}
      action={
        action !== undefined ? (
          action
        ) : repoId ? (
          <PublishItFree repoId={repoId} />
        ) : (
          <span>
            {copy("general.publishFree", "Publish it free:")}{" "}
            <code className="rounded bg-[var(--color-bg-elevated)] px-1.5 py-0.5">
              repowise publish
            </code>
          </span>
        )
      }
    />
  );
}
