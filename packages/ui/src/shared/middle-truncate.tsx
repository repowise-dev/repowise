import { cn } from "../lib/cn";

// The tail never grows past this many characters, so the head keeps most of a
// narrow row. Long enough for suffixes like "-production" or "-frontend".
const MAX_TAIL = 12;
// Fallback tail for names with no separator near the end (camelCase, one word).
const PLAIN_TAIL = 8;
const SEPARATOR = /[-_./ ]/;

/**
 * Split a name into a head that may be cut and a tail that always shows.
 *
 * Names that share a prefix ("acme-payments-staging", "acme-payments-prod")
 * differ at the end, which plain end truncation hides. The tail is the longest
 * run of trailing separator-led segments that fits in MAX_TAIL characters, or
 * the last PLAIN_TAIL characters when no separator is close enough.
 */
export function splitTail(name: string): [head: string, tail: string] {
  if (name.length <= MAX_TAIL + 4) return [name, ""];
  let start = -1;
  for (let i = name.length - 2; i >= name.length - MAX_TAIL; i--) {
    if (SEPARATOR.test(name[i]!)) start = i;
  }
  if (start <= 0) start = name.length - PLAIN_TAIL;
  return [name.slice(0, start), name.slice(start)];
}

interface MiddleTruncateProps {
  text: string;
  className?: string;
}

/**
 * One-line text that, when it overflows, cuts in the middle and keeps the end
 * visible ("acme-payments-se…-staging"). Pure CSS: text that fits renders
 * unchanged at any width. Callers keep a `title` with the full text.
 */
export function MiddleTruncate({ text, className }: MiddleTruncateProps) {
  const [head, tail] = splitTail(text);
  return (
    <span className={cn("flex min-w-0", className)}>
      <span className="truncate">{head}</span>
      {tail && <span className="shrink-0 whitespace-pre">{tail}</span>}
    </span>
  );
}
