"use client";

/** "Tests": one line says what to run and why; the commands and the list open on request. */

import { useId, useRef, useState } from "react";
import { cn } from "../lib/cn";
import { formatNumber } from "../lib/format";
import { writeClipboard } from "../health/ai-prompt-button";
import { Skeleton, SkeletonRegion } from "../ui/skeleton";
import { ACTION, BODY, DIM, FOCUS, H2, INK, PathRef, SECTION, SMALL, useShowAll } from "./review-parts";
import type { ReviewTests } from "./review-tests";
import { count } from "./review-status";

const FIRST = 12;
const COPIED_MS = 1400;

/** Selects an element's text, for a reader whose browser refused the copy. */
export function selectText(el: HTMLElement | null): void {
  if (el) window.getSelection()?.selectAllChildren(el);
}

/** Text with its `code` parts in the code face. */
function CodeText({ text }: { text: string }) {
  return text.split("`").map((part, i) =>
    i % 2 === 1 ? (
      <code key={i} className={cn("font-mono text-xs", INK)}>
        {part}
      </code>
    ) : (
      part
    ),
  );
}

function Command({ text }: { text: string }) {
  const [state, setState] = useState<"copied" | "refused" | null>(null);
  const pre = useRef<HTMLPreElement>(null);
  const copy = async () => {
    const ok = await writeClipboard(text);
    if (!ok) selectText(pre.current);
    setState(ok ? "copied" : "refused");
    window.setTimeout(() => setState(null), COPIED_MS);
  };
  return (
    <div className="relative mt-3 rounded-lg bg-[var(--color-bg-inset)]">
      <pre
        ref={pre}
        tabIndex={0}
        aria-label="Test command"
        className={cn("max-h-40 overflow-auto whitespace-pre-wrap py-3 pl-3.5 pr-[74px] font-mono text-xs leading-[1.6] [overflow-wrap:anywhere]", INK, FOCUS)}
      >
        {text}
      </pre>
      <button type="button" className={cn(ACTION, "absolute right-3.5 top-3 max-sm:min-h-0")} onClick={() => void copy()}>
        {state === "copied" ? "Copied" : state === "refused" ? "Selected" : "Copy"}
      </button>
    </div>
  );
}

/** What the commands cover, so they are never taken for the whole list. */
function commandsWords(t: ReviewTests): string {
  const n = t.commands.length;
  const packages = t.packages.length;
  // A command for a whole package runs more than the tests listed, and how many is not known.
  if (packages === n) return `${n === 1 ? "Runs" : `These ${n} commands run`} whole packages, so more than the tests listed.`;
  if (packages > 0) return `Of these ${n} commands, ${n - packages} ${n - packages === 1 ? "names" : "name"} test files and ${packages} ${packages === 1 ? "runs" : "run"} whole packages, so more than the tests listed.`;
  const run = n === 1 ? "Runs" : `These ${n} commands run`;
  if (t.commanded < t.total) return `${run} ${formatNumber(t.commanded)} of the ${count(t.total, t.unit)}.`;
  return `${run} all ${formatNumber(t.total)}.`;
}

function closestWords({ files, commands, withoutCommand, packages }: ReviewTests["closest"]): string {
  const missing = withoutCommand.length;
  const run = `${commands.length === 1 ? "Runs" : `These ${commands.length} commands run`} the ${count(files.length - missing, "closest test file")}.`;
  if (missing === 0) return run;
  return packages.length > 0 ? `${run} A command for a whole package may run the other ${formatNumber(missing)}.` : `${run} No command is known for ${count(missing, "more")}.`;
}

function CommandList({ words, commands }: { words: string; commands: string[] }) {
  return (
    <div>
      <p className={SMALL}>{words}</p>
      {commands.map((c) => (
        <Command key={c} text={c} />
      ))}
    </div>
  );
}

function Commands({ t }: { t: ReviewTests }) {
  const { closest, commands } = t;
  const first = closest.commands;
  const same = first.length === commands.length && first.every((c, i) => c === commands[i]);
  // Known from the blast radius only: the selection has no command of its own.
  const packages = closest.packages.filter((c) => !commands.includes(c));
  const known = first.length + commands.length + packages.length;
  return (
    <>
      {first.length > 0 && <CommandList words={closestWords(closest)} commands={first} />}
      {packages.length > 0 && (
        <CommandList words={`${packages.length === 1 ? "Runs" : `These ${packages.length} commands run`} whole packages, so more than the closest tests.`} commands={packages} />
      )}
      {commands.length > 0 && !same && <CommandList words={commandsWords(t)} commands={commands} />}
      {known === 0 && t.total > 0 && (
        <p className={SMALL}>No command is known here. The test prompt asks your agent to find it in the project scripts.</p>
      )}
      {t.state === "all" && known > 0 && <p className={SMALL}>No single command is known for the whole suite.</p>}
    </>
  );
}

function Reasons({ t }: { t: ReviewTests }) {
  if (t.reasons.length + t.moreReasons < 2) return null;
  return (
    <div>
      <p className={SMALL}>Why the whole suite runs:</p>
      <ul className={cn("mt-1 space-y-1 text-xs leading-[1.6] [overflow-wrap:anywhere]", DIM)}>
        {t.reasons.map((r) => (
          <li key={r}>{r}</li>
        ))}
        {t.moreReasons > 0 && <li>{count(t.moreReasons, "more reason")}.</li>}
      </ul>
    </div>
  );
}

function List({ t }: { t: ReviewTests }) {
  const { all, showAll, list } = useShowAll<HTMLUListElement>(FIRST);
  const shown = all ? t.list : t.list.slice(0, FIRST);
  if (t.list.length === 0) return null;
  return (
    <div>
      {t.listNote && <p className={SMALL}>{t.listNote}</p>}
      <ul ref={list} className="mt-1">
        {shown.map((x) => (
          <li key={x.path} className="flex flex-wrap justify-between gap-x-3.5 gap-y-0.5 py-[5px] text-xs">
            <PathRef path={x.path} href={undefined} />
            {x.why && <span className={DIM}>{x.why}</span>}
          </li>
        ))}
      </ul>
      {t.list.length > shown.length && (
        <button type="button" className={cn(ACTION, "mt-1.5")} onClick={showAll}>
          {t.total > t.list.length
            ? `Show the first ${formatNumber(t.list.length)} of ${formatNumber(t.total)}`
            : `Show all ${formatNumber(t.list.length)}`}
        </button>
      )}
    </div>
  );
}

const hasDetail = (t: ReviewTests) => t.list.length > 0 || t.commands.length > 0 || t.reasons.length + t.moreReasons > 1;

export function TestsSection({ tests }: { tests: ReviewTests | null }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <section aria-labelledby="review-tests" className={SECTION}>
      <h2 id="review-tests" className={H2}>
        Tests
      </h2>
      {tests === null ? (
        <SkeletonRegion className="mt-2 space-y-2" label="Scoring the change and selecting its tests..." showLabel>
          <Skeleton className="h-4 w-96 max-w-full" />
        </SkeletonRegion>
      ) : (
        <>
          <p className={cn("mt-1 max-w-[80ch] [overflow-wrap:anywhere]", BODY)}>
            <span className={INK}>{tests.head}</span> {tests.why}
          </p>
          {tests.hint && (
            <p className={cn("mt-1", SMALL)}>
              <CodeText text={tests.hint} />
            </p>
          )}
          {hasDetail(tests) && (
            <button
              type="button"
              aria-expanded={open}
              aria-controls={open ? id : undefined}
              className={cn(ACTION, "mt-2.5")}
              onClick={() => setOpen((v) => !v)}
            >
              {open ? "Hide tests" : "Show tests"}
            </button>
          )}
          {open && (
            <div id={id} className="mt-4 space-y-4">
              <Commands t={tests} />
              <Reasons t={tests} />
              <List t={tests} />
            </div>
          )}
        </>
      )}
    </section>
  );
}
