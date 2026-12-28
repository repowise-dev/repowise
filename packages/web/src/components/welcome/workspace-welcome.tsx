"use client";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import { useSearchParams } from "next/navigation";
import useSWR, { type SWRConfiguration } from "swr";
import { useFormatter, useTranslations } from "next-intl";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@repowise-dev/ui/ui/dialog";
import { workspacePrompt } from "@repowise-dev/ui/onboarding/first-prompts";
import { getOnboardingState, updateOnboardingState } from "@/lib/api/setup";
import { getWorkspaceFirstCalls, getWorkspaceSetup, type WorkspaceSetupResponse } from "@/lib/api/workspace";
import { getMetaVersion } from "@/lib/api/meta";
import { isNewBrowser, markVersionSeen, sessionMomentTaken, takeSessionMoment } from "@/lib/release-moment";
import { decideWelcome } from "@/lib/welcome-moment";
import {
  MOMENT_BODY,
  MOMENT_CAPTION,
  MOMENT_DISPLAY,
  MOMENT_EYEBROW,
  MOMENT_ENTER,
  MOMENT_FIGURE,
  MOMENT_GROUND,
  MOMENT_GUTTER,
  MOMENT_LINK,
  MOMENT_SHEET,
  MomentBand,
  MOMENT_HEADING,
  MOMENT_LIST,
} from "@/components/layout/moment-shell";
import { nextAsk, withFirstCalls, type FirstCalls } from "./first-call-wait";
import { FIRST_CALL_POLL_MS, SIZE, StepFooter, advancesOnEnter } from "./welcome-dialog";
import { CopyQuestion, TIPS_AFTER_MS } from "./welcome-step-agent";

const STEPS = ["repos", "agent", "ask"] as const;
type Step = (typeof STEPS)[number];

/** The per-machine mark the workspace welcome stamps, beside the repo ids. */
export const WORKSPACE_WELCOME_KEY = "workspace";

/** Cross-repo figures the workspace landing already read on the server. */
export interface WorkspaceWelcomeFacts {
  /** The workspace's name; null when it has none. */
  name: string | null;
  /** Indexed members and their files. */
  repoCount: number;
  fileCount: number;
  /** Contract links from one member to another; null when not read. */
  contractLinks: number | null;
  /** The pair that changed together most. */
  /** `sessions`: the work sessions the busiest cross-repo file pair shared. */
  topCoChange: { a: string; b: string; sessions: number } | null;
  /** The least healthy member and its figure as the overview's ribbon prints it. */
  lowest: { name: string; value: string } | null;
  /** Members with no index yet. */
  notIndexed: string[];
  /** Indexed members' aliases, for the first questions. */
  members: string[];
}

/**
 * The workspace's welcome on `/workspace`: once per machine for a new
 * browser, or with `?tour=1`. Members then skip their own (see
 * `WelcomeMoment`). Shares the session's one interruption with What's new.
 */
export function WorkspaceWelcomeMoment({ facts }: { facts: WorkspaceWelcomeFacts }) {
  const search = useSearchParams()?.toString() ?? "";
  const [open, setOpen] = useState(false);
  const decided = useRef<string | null>(null);

  useEffect(() => {
    if (decided.current === search) return;
    decided.current = search;
    void decideWorkspaceWelcome(search, facts.repoCount).then((show) => {
      if (show) setOpen(true);
    });
  }, [search, facts.repoCount]);

  return <WorkspaceWelcomeDialog open={open} onOpenChange={setOpen} facts={facts} />;
}

/** Whether it opens, stamping what an automatic open records. */
async function decideWorkspaceWelcome(search: string, repoCount: number): Promise<boolean> {
  const state = await getOnboardingState().catch(() => null);
  const seen = state ? Boolean(state.welcome_seen?.[WORKSPACE_WELCOME_KEY]) : null;
  const mode = decideWelcome({
    search: search ? `?${search}` : "",
    fileCount: repoCount,
    seen,
    newBrowser: isNewBrowser(),
    sessionTaken: sessionMomentTaken(),
  });
  if (mode === "none") return false;
  if (mode === "auto") {
    takeSessionMoment();
    try {
      const meta = await getMetaVersion();
      if (meta.server_version) markVersionSeen(meta.server_version);
    } catch {
      /* What's new waits for the next session */
    }
  }
  if (mode === "auto" || seen === false) {
    await updateOnboardingState({ welcome_seen_repo: WORKSPACE_WELCOME_KEY }).catch(() => undefined);
  }
  dropTourParam();
  return true;
}

function dropTourParam(): void {
  const url = new URL(window.location.href);
  if (!url.searchParams.has("tour")) return;
  url.searchParams.delete("tour");
  window.history.replaceState(window.history.state, "", url);
}

/** The first call any member's index has seen; null while none has. */
export function firstWorkspaceCall(setup: WorkspaceSetupResponse | null | undefined): string | null {
  const calls = (setup?.repos ?? []).map((r) => r.first_call_at).filter((v): v is string => Boolean(v));
  return calls.sort()[0] ?? null;
}

export function WorkspaceWelcomeDialog({
  open,
  onOpenChange,
  facts,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  facts: WorkspaceWelcomeFacts;
}) {
  const t = useTranslations("welcome");
  const [index, setIndex] = useState(0);
  const step: Step = STEPS[index]!;
  const last = index === STEPS.length - 1;
  const heading = useRef<HTMLHeadingElement>(null);
  const body = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (open) setIndex(0);
  }, [open]);
  useEffect(() => {
    if (!open) return;
    body.current?.scrollTo?.({ top: 0 });
    heading.current?.focus();
  }, [index, open]);

  const { setup, reading, firstCall } = useWorkspaceFirstCall(open, open && step === "agent");
  const close = () => onOpenChange(false);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        data-moment
        className={`${MOMENT_GROUND} ${MOMENT_SHEET} ${SIZE}`}
        onOpenAutoFocus={(e) => {
          e.preventDefault();
          heading.current?.focus();
        }}
        onKeyDown={(e) => {
          if (!last && advancesOnEnter(e)) {
            e.preventDefault();
            setIndex(index + 1);
          }
        }}
      >
        <div ref={body} className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
          <MomentBand tone="welcome">
            <p className={`${MOMENT_EYEBROW} pr-10`}>{t("eyebrow")}</p>
            <div key={step} className={MOMENT_ENTER}>
              <WorkspaceStepText step={step} facts={facts} headingRef={heading} />
            </div>
          </MomentBand>

          <div key={step} className={`${MOMENT_GUTTER} py-6 ${MOMENT_ENTER}`}>
            {step === "repos" && <WorkspaceCards facts={facts} onNavigate={close} />}
            {step === "agent" && <WorkspaceAgent setup={setup} reading={reading} firstCall={firstCall} />}
            {step === "ask" && <WorkspaceAsk members={facts.members} />}
          </div>
        </div>

        <StepFooter
          steps={STEPS}
          index={index}
          nextLabel={index === 0 ? t("nextAgent") : t("nextAsk")}
          finishHref="/workspace/setup"
          onStep={setIndex}
          onClose={close}
        />
      </DialogContent>
    </Dialog>
  );
}

const NO_CALLS: FirstCalls = {};

// SWR stops an interval on an error, so a failed answer is asked for again.
const FIRST_CALLS_SWR: SWRConfiguration<FirstCalls> = {
  revalidateOnFocus: false,
  dedupingInterval: 0,
  onErrorRetry: (_error, _key, _config, ask, opts) => void setTimeout(() => void ask(opts), FIRST_CALL_POLL_MS),
};

/** The members' setup while the dialog is open; while `watching` (step 2), it
 *  waits for the first call, asking what `nextAsk` says. */
function useWorkspaceFirstCall(open: boolean, watching: boolean) {
  const [waiting, setWaiting] = useState(false);
  const reread = useRef(new Set<string>());
  const { data: loaded, isLoading: reading, mutate: readSetup } = useSWR(open ? ["workspace-setup", "welcome"] : null, () => getWorkspaceSetup(), {
    revalidateOnFocus: false,
    shouldRetryOnError: false,
  });
  const { data: calls = NO_CALLS } = useSWR(open ? ["workspace-first-calls", "welcome"] : null, getWorkspaceFirstCalls, {
    ...FIRST_CALLS_SWR,
    refreshInterval: waiting ? FIRST_CALL_POLL_MS : 0,
  });
  useEffect(() => {
    const next = watching ? nextAsk(loaded, calls, reread.current) : null;
    setWaiting(next !== null);
    if (next !== "setup") return;
    Object.keys(calls).forEach((alias) => reread.current.add(alias));
    void readSetup();
  }, [watching, loaded, calls, readSetup]);
  const setup = useMemo(() => (loaded ? withFirstCalls(loaded, calls) : null), [loaded, calls]);
  return { setup, reading, firstCall: firstWorkspaceCall(setup) };
}

/** A step's title and lede in the band. */
function WorkspaceStepText({
  step,
  facts,
  headingRef,
}: {
  step: Step;
  facts: WorkspaceWelcomeFacts;
  headingRef: RefObject<HTMLHeadingElement | null>;
}) {
  const t = useTranslations("welcome");
  return (
    <>
      <DialogTitle ref={headingRef} tabIndex={-1} className={`${MOMENT_DISPLAY} mt-1 outline-none`}>
        {step === "repos" &&
          (facts.name
            ? t("workspace.title", { count: facts.repoCount, name: facts.name })
            : t("workspace.titleNoName", { count: facts.repoCount }))}
        {step === "agent" && t("agent.title")}
        {step === "ask" && t("ask.title")}
      </DialogTitle>
      <DialogDescription
        className={`${MOMENT_BODY} mt-2 max-w-[56ch] text-[var(--color-text-secondary)] [text-wrap:pretty]`}
      >
        {step === "repos" && t("workspace.lede", { files: facts.fileCount })}
        {step === "agent" && t("workspace.agentLede")}
        {step === "ask" && t("ask.ledeWorkspace")}
      </DialogDescription>
    </>
  );
}

const mono = (chunks: ReactNode) => <span className="font-mono text-[0.95em]">{chunks}</span>;

/** Step 1: what the workspace view already measured across members. One
 *  whose figure was not read is left out. */
function WorkspaceCards({ facts, onNavigate }: { facts: WorkspaceWelcomeFacts; onNavigate: () => void }) {
  const t = useTranslations("welcome.workspace");
  const format = useFormatter();
  const cards: { key: string; label: string; value: string; unit: string; caption: ReactNode; href: string; open: string }[] = [];
  if (facts.contractLinks != null && facts.contractLinks > 0) {
    cards.push({
      key: "contracts",
      label: t("contracts.label"),
      value: format.number(facts.contractLinks),
      unit: t("contracts.unit", { count: facts.contractLinks }),
      caption: t("contracts.caption"),
      href: "/workspace/contracts",
      open: t("contracts.open"),
    });
  }
  if (facts.topCoChange) {
    cards.push({
      key: "coChanges",
      label: t("coChanges.label"),
      value: format.number(facts.topCoChange.sessions),
      unit: t("coChanges.unit", { count: facts.topCoChange.sessions }),
      caption: t.rich("coChanges.caption", { a: facts.topCoChange.a, b: facts.topCoChange.b, mono }),
      href: "/workspace/co-changes",
      open: t("coChanges.open"),
    });
  }
  if (facts.lowest) {
    cards.push({
      key: "lowest",
      label: t("lowest.label"),
      value: facts.lowest.value,
      unit: "",
      caption: t.rich("lowest.caption", { name: facts.lowest.name, count: facts.repoCount, mono }),
      href: "/workspace",
      open: t("lowest.open"),
    });
  }
  if (facts.notIndexed.length > 0) {
    cards.push({
      key: "notIndexed",
      label: t("notIndexed.label"),
      value: format.number(facts.notIndexed.length),
      unit: t("notIndexed.unit", { count: facts.notIndexed.length }),
      caption: t.rich("notIndexed.caption", {
        names: facts.notIndexed.slice(0, 3).join(", "),
        count: facts.notIndexed.length,
        mono,
      }),
      href: "/workspace",
      open: t("notIndexed.open"),
    });
  }
  if (cards.length === 0) return null;
  return (
    <section aria-labelledby="workspace-standout">
      <h3 id="workspace-standout" className={`${MOMENT_HEADING} mb-3`}>
        {t("standout")}
      </h3>
      <ul className="grid grid-cols-1 gap-x-8 gap-y-5 min-[561px]:grid-cols-2">
        {cards.map((c) => (
          <li key={c.key} className={"flex min-w-0 flex-col border-t border-[var(--color-border-default)] pt-3"}>
            <p className="text-xs text-[var(--color-text-tertiary)]">{c.label}</p>
            <p className="mt-1 flex items-baseline gap-2">
              <span className={MOMENT_FIGURE}>{c.value}</span>
              {c.unit && <span className="text-xs text-[var(--color-text-secondary)]">{c.unit}</span>}
            </p>
            <p className={`${MOMENT_CAPTION} mt-1 [overflow-wrap:anywhere]`}>{c.caption}</p>
            <Link href={c.href} onClick={onNavigate} className={`${MOMENT_LINK} mt-auto self-start pt-2`}>
              {c.open}
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** Step 2: one workspace server answers about every member, so the wait is
 *  for the first call on any of them. Tips show after two minutes. */
function WorkspaceAgent({
  setup,
  reading,
  firstCall,
}: {
  setup: WorkspaceSetupResponse | null;
  /** The setup is still being read: not yet a reason to say it could not be. */
  reading: boolean;
  firstCall: string | null;
}) {
  const t = useTranslations("welcome.agent");
  const tw = useTranslations("welcome.workspace");
  const format = useFormatter();
  const waiting = Boolean(setup) && !firstCall;
  const [tipsDue, setTipsDue] = useState(false);
  useEffect(() => {
    setTipsDue(false);
    if (!waiting) return;
    const timer = window.setTimeout(() => setTipsDue(true), TIPS_AFTER_MS);
    return () => window.clearTimeout(timer);
  }, [waiting]);

  const members = (setup?.repos ?? []).filter((r) => r.status === "available");
  return (
    <section aria-labelledby="workspace-agent">
      <h3 id="workspace-agent" className={`${MOMENT_HEADING} mb-3`}>
        {tw("membersLabel")}
      </h3>
      {members.length === 0 ? (
        !reading && <p className={MOMENT_CAPTION}>{tw("agentUnknown")}</p>
      ) : (
        <ul className="divide-y divide-[var(--color-border-default)]">
          {members.map((r) => (
            <li key={r.alias} className="flex items-center justify-between gap-4 py-3 first:pt-0">
              <span className={`${MOMENT_BODY} min-w-0 font-medium text-[var(--color-text-primary)] [overflow-wrap:anywhere]`}>
                {r.alias}
              </span>
              <span className="shrink-0 text-xs text-[var(--color-text-tertiary)]">
                {r.first_call_at ? t("firstCall", { when: format.relativeTime(new Date(r.first_call_at), new Date()) }) : t("waiting")}
              </span>
            </li>
          ))}
        </ul>
      )}
      {waiting && (
        <p role="status" className={`${MOMENT_CAPTION} mt-4`}>
          {tw("waitingNote")}
        </p>
      )}
      {tipsDue && (
        <div role="status" className="mt-3 space-y-1">
          <p className={`${MOMENT_CAPTION} font-medium text-[var(--color-text-primary)]`}>{t("tips.title")}</p>
          <p className={MOMENT_CAPTION}>{tw("tip")}</p>
          <p className={MOMENT_CAPTION}>{t.rich("tips.doctor", { mono: (c) => <span className="font-mono">{c}</span> })}</p>
        </div>
      )}
    </section>
  );
}

/** Step 3: the cross-repo question from the shared first prompts. */
function WorkspaceAsk({ members }: { members: string[] }) {
  const questions = members.length > 0 ? [workspacePrompt(members)] : [];
  if (questions.length === 0) return null;
  return (
    <ul className={MOMENT_LIST}>
      {questions.map((q) => (
        <li key={q} className="flex items-center justify-between gap-4 py-1">
          <span className={`${MOMENT_BODY} min-w-0 py-2 text-[var(--color-text-primary)] [overflow-wrap:anywhere]`}>{q}</span>
          <CopyQuestion text={q} />
        </li>
      ))}
    </ul>
  );
}
