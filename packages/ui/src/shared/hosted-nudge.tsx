"use client";

import { useSettingsCopy } from "../settings/settings-copy";

import * as React from "react";

import { DismissibleNotice, type NoticeTone } from "./dismissible-notice";

const STORAGE_PREFIX = "repowise:hosted-nudge-dismissed:";

/** Whether this browser dismissed the tip `id`; false when storage is blocked. */
export function hostedNudgeDismissed(id: string): boolean {
  try {
    return window.localStorage.getItem(STORAGE_PREFIX + id) === "1";
  } catch {
    return false;
  }
}

export interface HostedNudgeProps {
  /** Remembers the dismissal, per browser. */
  id: string;
  /** One sentence on what repowise.dev adds here. */
  text: React.ReactNode;
  /** The "See how" link. Opens in a new tab. */
  href: string;
  /** The free next step, rendered before "See how". */
  action?: React.ReactNode;
  /** `neutral` for a quiet line where the page's one point of attention is elsewhere: rule, icon and link all neutral. */
  tone?: NoticeTone | undefined;
  className?: string;
}

/**
 * A dismissible tip about repowise.dev. Dismissal is kept in `localStorage`;
 * when storage is unavailable the tip still renders and a dismissal lasts
 * until the page reloads.
 */
export function HostedNudge({ id, text, href, action, tone = "info", className }: HostedNudgeProps) {
  // Hidden until the mount effect reads storage, so SSR and the first client
  // render agree and a dismissed tip never flashes.
  const [dismissed, setDismissed] = React.useState(true);
  const copy = useSettingsCopy();

  React.useEffect(() => {
    try {
      setDismissed(window.localStorage.getItem(STORAGE_PREFIX + id) === "1");
    } catch {
      setDismissed(false);
    }
  }, [id]);

  if (dismissed) return null;

  const dismiss = () => {
    try {
      window.localStorage.setItem(STORAGE_PREFIX + id, "1");
    } catch {
      /* Storage unavailable: hide for this page only. */
    }
    setDismissed(true);
  };

  return (
    <DismissibleNotice
      tone={tone}
      onDismiss={dismiss}
      dismissLabel={copy("general.dismiss", "Dismiss this repowise.dev tip")}
      {...(className ? { className } : {})}
      action={
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
          {action}
          <a
            href={href}
            target="_blank"
            rel="noopener noreferrer"
            className={
              tone === "neutral"
                ? "text-[var(--color-text-secondary)] underline decoration-[var(--color-border-default)] underline-offset-2 hover:text-[var(--color-text-primary)]"
                : "text-[var(--color-accent-primary)] hover:underline"
            }
          >
            {copy("general.see", "See how")}
          </a>
        </div>
      }
    >
      {text}
    </DismissibleNotice>
  );
}
