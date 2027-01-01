"use client";

/**
 * One way to print a repository path. The file name is what a reader
 * recognises, so no mode ever cuts it; the directory gives way first.
 *
 * - `name-first` (lists, tables): name, then the dim directory, which clips
 *   in the middle so its first and last folders stay.
 * - `distinguishing` (compact sets of siblings): the shortest suffix that
 *   tells the set apart, from {@link disambiguateBasenames} computed once by
 *   the caller and passed as `labels`.
 * - `stacked` (narrow panels): the name on its own line, the directory below.
 *   With `labels`, the folders that tell siblings apart clip last, from the start.
 * - `full` (drawers, headers): every segment, wrapping only after a slash.
 * - `middle-ellipsis` (one-line inline mentions): the path in reading order,
 *   clipped in the middle by the box width, never by a character count.
 *
 * Abbreviated modes keep the whole path (and `:line`) as the accessible name
 * and in a tooltip that opens on hover and on keyboard focus of the link,
 * button or row that holds it. Strings are English props so
 * every host app can translate them.
 */

import * as React from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Check, Copy } from "lucide-react";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "../ui/tooltip";
import { cn } from "../lib/cn";
import { foldPackagePrefix, pathWithLine, splitDirTail, splitPath } from "../lib/path-parts";
import { INLINE_LINK } from "./link-styles";

const TOOLTIP_DELAY_MS = 300;

export type FilePathMode = "name-first" | "stacked" | "distinguishing" | "full" | "middle-ellipsis";

export interface FilePathProps {
  path: string;
  mode?: FilePathMode;
  /** A line (`42`) or range (`12-40`) printed after the name. */
  line?: number | string | null | undefined;
  /** `stacked` only: a symbol in the file, printed after the name. */
  symbol?: string | null | undefined;
  /** `distinguishing` and `stacked`: labels from `disambiguateBasenames(siblings)`, computed once per set. */
  labels?: ReadonlyMap<string, string> | undefined;
  /** Print `packages/<x>/src/` as a grey `<x>` and drop a namespace that repeats it. Display only. */
  fold?: boolean;
  /** A copy-path button beside the path. Not inside a link or button: it is a button itself. */
  copyable?: boolean;
  /** The file name in the link style, for a path that is a link. */
  accent?: boolean;
  className?: string;
  copyLabel?: string;
  copiedLabel?: string;
}

/** A segment longer than this may also wrap after an underscore, so it never breaks inside a word. */
const LONG_SEGMENT = 24;

function UnderscoreBreaks({ text }: { text: string }) {
  return text.split(/(?<=_)/).map((part, i) => (
    <React.Fragment key={i}>
      {i > 0 ? <wbr /> : null}
      {part}
    </React.Fragment>
  ));
}

/** A slash-separated string that may wrap only after its slashes, or a `_` in a long segment. `<wbr>`, so copying stays clean. */
export function SlashBreaks({ text }: { text: string }) {
  const segments = text.split("/");
  return (
    <>
      {segments.map((segment, i) => (
        <React.Fragment key={i}>
          {segment.length > LONG_SEGMENT ? <UnderscoreBreaks text={segment} /> : segment}
          {i < segments.length - 1 ? (
            <>
              /<wbr />
            </>
          ) : null}
        </React.Fragment>
      ))}
    </>
  );
}

/** A symbol name that wraps after `::` or `.` before it breaks inside a word. */
function SymbolBreaks({ text }: { text: string }) {
  return (text.match(/.+?(?:::|\.|$)/g) ?? []).map((part, i) => (
    <React.Fragment key={i}>
      {i > 0 ? <wbr /> : null}
      {part}
    </React.Fragment>
  ));
}

const DIM = "text-[var(--color-text-tertiary)]";
// Elements that take focus for the path. Not any `[tabindex]`: a dialog's
// `tabindex="-1"` would open every tooltip in a drawer at once.
const HOST = 'a[href],button,summary,[role=option],[role=row],[role=menuitem],[tabindex="0"]';

/** The package a folded path starts in: a quiet word, parted from the text that follows it. */
function PackageTag({ pkg, leads }: { pkg: string; leads: boolean }) {
  return (
    <span className={cn("shrink-0 whitespace-nowrap", DIM)}>
      {pkg}
      {leads ? " ·" : null}
    </span>
  );
}

function LineSuffix({ line }: { line: number | string | null | undefined }) {
  if (line == null || line === "") return null;
  return <span className={cn("tabular-nums", DIM)}>:{line}</span>;
}

/** A directory that clips in the middle: the head gives way, the last folder stays.
 * The head shrinks alone, down to a letter and its ellipsis: narrower, one letter stood before the last
 * folder with no sign of a cut ("tintegration"). Only then the last folder is cut too. */
function DirClip({ dir, trailingSlash = false }: { dir: string; trailingSlash?: boolean }) {
  const { head, tail } = splitDirTail(dir);
  const end = trailingSlash ? "/" : "";
  return (
    <>
      {head ? <span className={cn("min-w-[2ch] shrink-[9999] truncate", DIM)}>{head}/</span> : null}
      <span className={cn("min-w-0 truncate", DIM)}>
        {tail}
        {end}
      </span>
    </>
  );
}

/**
 * A directory that never loses its end: the last `keep` folders hold their
 * width, and clip at the start only when they alone are wider than the row.
 */
function DirStart({ dir, keep }: { dir: string; keep: number }) {
  const { head, tail } = splitDirTail(dir, keep);
  return (
    <>
      {head ? <span className={cn("min-w-0 truncate", DIM)}>{head}</span> : null}
      {/* `rtl` puts the ellipsis at the start; `bdi` keeps the text itself in order. */}
      <span className={cn("max-w-full shrink-0 truncate [direction:rtl]", DIM)}>
        <bdi>
          {head ? "/" : ""}
          {tail}
        </bdi>
      </span>
    </>
  );
}

interface PieceProps {
  dir: string;
  name: string;
  pkg: string | null;
  line: FilePathProps["line"];
  nameClass: string | undefined;
  symbol: FilePathProps["symbol"];
  /** Last folders that must stay readable, because a sibling has the same name. */
  keep: number;
}

/** Every segment, wrapping only after a slash; the name at reading weight. */
function FullPieces({ dir, name, pkg, line, nameClass }: PieceProps) {
  return (
    <span className="[word-break:normal] [overflow-wrap:break-word]">
      {pkg ? <><PackageTag pkg={pkg} leads /> </> : null}
      {dir ? (
        <span className={DIM}>
          <SlashBreaks text={`${dir}/`} />
        </span>
      ) : null}
      <span className={cn("font-medium", nameClass)}>{name}</span>
      <LineSuffix line={line} />
    </span>
  );
}

/**
 * The file name in `name-first`: wider than its column, it wraps rather than
 * losing characters. `break-word` keeps its min-content width, so a table
 * column is not squeezed to one character.
 */
const NAME_CLS = "max-w-full shrink-0 whitespace-normal [overflow-wrap:break-word]";

/** The name first, then the package and a directory that clips. */
function NameFirstPieces({ dir, name, pkg, line, nameClass }: PieceProps) {
  return (
    <span className="flex min-w-0 items-baseline gap-1.5 whitespace-nowrap">
      <span className={cn(NAME_CLS, nameClass)}>
        {name}
        <LineSuffix line={line} />
      </span>
      {pkg ? <PackageTag pkg={pkg} leads={dir !== ""} /> : null}
      {dir ? (
        <span className="flex min-w-0 overflow-hidden">
          <DirClip dir={dir} />
        </span>
      ) : null}
    </span>
  );
}

/** The name on its own line, with the symbol; the directory quieter below. */
function StackedPieces({ dir, name, pkg, line, nameClass, symbol, keep }: PieceProps) {
  return (
    <span className="flex min-w-0 flex-col gap-0.5">
      <span className={cn("[overflow-wrap:anywhere]", nameClass)}>
        {name}
        <LineSuffix line={line} />
        {symbol ? <span className="text-[var(--color-text-secondary)]"> <SymbolBreaks text={symbol} /></span> : null}
      </span>
      {dir || pkg ? (
        <span className="flex min-w-0 items-baseline whitespace-nowrap text-[11px]">
          {pkg ? <span className="mr-1.5 flex shrink-0"><PackageTag pkg={pkg} leads={dir !== ""} /></span> : null}
          {dir ? <DirStart dir={dir} keep={keep} /> : null}
        </span>
      ) : null}
    </span>
  );
}

/** Path order on one line: distinguishing labels and middle-ellipsis mentions. */
function InlinePieces({ dir, name, pkg, line, nameClass }: PieceProps) {
  return (
    <span className="flex min-w-0 items-baseline whitespace-nowrap">
      {pkg ? <span className="mr-1.5 flex shrink-0"><PackageTag pkg={pkg} leads /></span> : null}
      {/* Clipped as one box, so its least width never pushes the name out. */}
      {dir ? <span className="flex min-w-0 overflow-hidden"><DirClip dir={dir} trailingSlash /></span> : null}
      {/* One line: the name stays whole and unwrapped; the directory clips first. */}
      <span className={cn("shrink-0 whitespace-nowrap", nameClass)}>{name}</span>
      <LineSuffix line={line} />
    </span>
  );
}

const PIECES: Record<FilePathMode, (props: PieceProps) => React.ReactElement> = {
  full: FullPieces,
  "name-first": NameFirstPieces,
  stacked: StackedPieces,
  distinguishing: InlinePieces,
  "middle-ellipsis": InlinePieces,
};

/** What the mode prints: a distinguishing label, or the (optionally folded) path. */
function displayed(path: string, mode: FilePathMode, labels: FilePathProps["labels"], fold: boolean) {
  if (mode === "distinguishing") return { pkg: null, rest: labels?.get(path) ?? splitPath(path).name };
  return fold ? foldPackagePrefix(path) : { pkg: null, rest: path };
}

function Visual({
  path,
  mode,
  line,
  labels,
  fold = false,
  accent,
  symbol,
}: Required<Pick<FilePathProps, "path" | "mode">> &
  Pick<FilePathProps, "line" | "labels" | "fold" | "accent" | "symbol">) {
  const { pkg, rest } = displayed(path, mode, labels, fold);
  const Pieces = PIECES[mode];
  return (
    <Pieces
      {...splitPath(rest)}
      pkg={pkg}
      line={line}
      nameClass={accent ? INLINE_LINK : undefined}
      symbol={symbol}
      keep={Math.max(1, (labels?.get(path)?.split("/").length ?? 0) - 1)}
    />
  );
}

/** True for keyboard focus; an engine without `:focus-visible` counts as keyboard. */
function isKeyboardFocus(el: HTMLElement): boolean {
  try {
    return el.matches(":focus-visible");
  } catch {
    return true;
  }
}

/**
 * Opens the tooltip while the link or row holding the path has keyboard focus.
 * A path with no such host stays out of the tab order, so a plain list does
 * not gain a tab stop per row; its full path is still the accessible name.
 * Imperative, so a long list mounts without a re-render per row.
 */
function useHostFocus(
  ref: React.RefObject<HTMLElement | null>,
  setOpen: (open: boolean) => void,
  active: boolean,
) {
  useEffect(() => {
    const el = ref.current;
    if (!active || !el) return;
    const host = el.parentElement?.closest<HTMLElement>(HOST);
    if (!host) return;
    const show = () => {
      if (isKeyboardFocus(host)) setOpen(true);
    };
    const hide = () => setOpen(false);
    host.addEventListener("focus", show);
    host.addEventListener("blur", hide);
    return () => {
      host.removeEventListener("focus", show);
      host.removeEventListener("blur", hide);
    };
  }, [ref, setOpen, active]);
}

/** The copy-path button on its own, for a path rendered inside a link. */
export function CopyPathButton({ text, label, copiedLabel }: { text: string; label: string; copiedLabel: string }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      /* clipboard blocked: the path stays selectable */
    }
  };
  return (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation();
        void copy();
      }}
      aria-label={copied ? copiedLabel : label}
      className={cn(
        // On touch, an invisible ::before grows the 12px icon to a 40px target; nothing moves.
        "ml-1 inline-flex shrink-0 items-center self-center rounded-sm hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] relative pointer-coarse:before:absolute pointer-coarse:before:-inset-y-3.5 pointer-coarse:before:-left-2 pointer-coarse:before:-right-[22px] pointer-coarse:before:content-['']",
        DIM,
      )}
    >
      {copied ? <Check className="h-3 w-3" aria-hidden /> : <Copy className="h-3 w-3" aria-hidden />}
    </button>
  );
}

export function FilePath({
  path,
  mode = "name-first",
  line,
  labels,
  fold = false,
  copyable = false,
  accent = false,
  symbol,
  className,
  copyLabel = "Copy path",
  copiedLabel = "Copied",
}: FilePathProps) {
  const ref = useRef<HTMLSpanElement>(null);
  const [open, setOpen] = useState(false);
  // The tooltip machinery mounts on first hover or focus, so a list of a
  // thousand paths mounts no Radix provider, root or listener per row, and
  // the path still works in hosts that mount no ambient TooltipProvider.
  const [armed, setArmed] = useState(false);
  const reveal = useCallback((next: boolean) => {
    if (next) setArmed(true);
    setOpen(next);
  }, []);
  // Arming replaces the trigger's DOM node, and a press that starts on one node
  // and ends on another is no click. So a hover arms only once it has rested,
  // a press cancels it, and touch, which has no hover, never starts it. Radix
  // does not see that first hover, so it opens the tooltip too.
  const hoverTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const cancelHover = useCallback(() => clearTimeout(hoverTimer.current), []);
  const armOnHover = useCallback(
    (e: React.PointerEvent) => {
      if (e.pointerType === "touch") return;
      cancelHover();
      hoverTimer.current = setTimeout(() => reveal(true), TOOLTIP_DELAY_MS);
    },
    [cancelHover, reveal],
  );
  useEffect(() => cancelHover, [cancelHover]);
  const full = pathWithLine(path, line) + (symbol ? `::${symbol}` : "");
  // `full` shows every character in reading order, and a bare top-level
  // file is already its whole path: neither needs a second, hidden copy.
  const abbreviated = mode !== "full" && (path.includes("/") || full !== path);
  useHostFocus(ref, reveal, abbreviated);

  const visual = (
    <Visual path={path} mode={mode} line={line} labels={labels} fold={fold} accent={accent} symbol={symbol} />
  );
  const copy = copyable ? <CopyPathButton text={path} label={copyLabel} copiedLabel={copiedLabel} /> : null;

  if (!abbreviated) {
    return (
      <span
        data-path={path}
        className={cn("min-w-0 font-mono text-xs", mode === "full" ? "inline" : "inline-flex max-w-full", className)}
      >
        {visual}
        {copy}
      </span>
    );
  }

  const trigger = (
    <span
      ref={ref}
      className="flex min-w-0 max-w-full"
      onPointerEnter={armed ? undefined : armOnHover}
    >
      <span className="sr-only">{full}</span>
      <span aria-hidden className="flex min-w-0">
        {visual}
      </span>
    </span>
  );

  return (
    // Caught here, on a node arming does not remount.
    <span
      data-path={path}
      className={cn("inline-flex min-w-0 max-w-full items-baseline font-mono text-xs", className)}
      onPointerLeave={cancelHover}
      onPointerDown={cancelHover}
    >
      {armed ? (
        <TooltipProvider delayDuration={TOOLTIP_DELAY_MS}>
          <Tooltip open={open} onOpenChange={setOpen}>
            <TooltipTrigger asChild>{trigger}</TooltipTrigger>
            <TooltipContent className="max-w-[min(36rem,90vw)] font-mono [overflow-wrap:anywhere]">{full}</TooltipContent>
          </Tooltip>
        </TooltipProvider>
      ) : (
        trigger
      )}
      {copy}
    </span>
  );
}
