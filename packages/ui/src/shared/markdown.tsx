"use client";

/**
 * The one themed markdown renderer.
 *
 * Used by chat replies, decision records, the graph doc panel and the artifact
 * panel. It exists so none of those reach for `prose` — Tailwind Typography is
 * banned on our markdown, because every element here is already themed through
 * our tokens and the plugin only contributes damage (it prints literal
 * backticks via `code::before`, and `prose-invert` is a static class that
 * cannot follow the theme).
 *
 * Chat is a *reading* surface, not a chrome surface: an answer is read top to
 * bottom the way a wiki page is, so it runs the reading scale from the design
 * language (16px body, a real heading ladder) rather than the 12/14 chrome
 * sizes it used to. Headings previously landed at 16/14/14 against 14px body,
 * which is the "bolded body" failure — a heading that differs from the text
 * around it by weight alone.
 *
 * The face stays sans. Serif is bounded to the named wiki reading surfaces so
 * the mark keeps meaning "this is a document"; a reply is prose, not a document.
 *
 * `density="narrow"` steps the reading scale down to 14px for the chat dock;
 * `density="compact"` keeps the chrome scale for side panels where 16px body
 * would not fit the column. One component, one prop, not a second renderer.
 *
 * Streaming is read from context rather than baked into the component map, so
 * the map keeps its identity when an answer completes: code blocks stay
 * mounted in their final frame instead of remounting with a height jump.
 *
 * Inline code is deliberately *not* accent-coloured. Nothing here resolves to a
 * page, so an accent path would be decoration on something that does not
 * respond — the exact anti-pattern rule 9 was written for, and the one the wiki
 * renderer already fixed.
 */

import {
  createContext,
  lazy,
  Suspense,
  useContext,
  useMemo,
  type ComponentPropsWithoutRef,
  type ReactNode,
} from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Components } from "react-markdown";
import { CodeFrame, HighlightedCodeBlock } from "./code-block";

// Mermaid pulls a heavy renderer that is strictly client-side. Lazy-load it so
// it never enters the chat bundle (or SSR pass) unless a reply actually contains
// an inline ```mermaid block — parity with the wiki/docs reader.
const MermaidDiagram = lazy(() =>
  import("../wiki/mermaid-diagram").then((m) => ({ default: m.MermaidDiagram })),
);

const MICRO_LABEL =
  "font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]";

export type MarkdownDensity = "reading" | "narrow" | "compact";

interface Scale {
  h1: string;
  h2: string;
  h3: string;
  body: string;
  list: string;
  block: string;
  code: string;
  gap: string;
  listIndent: string;
  rule: string;
  /** Table width rule. Only the reading column can afford a 640px floor. */
  table: string;
}

const SCALES: Record<MarkdownDensity, Scale> = {
  reading: {
    h1: "text-2xl mt-8 mb-3",
    h2: "text-xl mt-7 mb-2.5",
    h3: "text-lg mt-6 mb-2",
    body: "text-base",
    list: "text-[15.5px] space-y-1.5",
    block: "my-4",
    code: "text-sm",
    gap: "mb-4",
    listIndent: "ml-5",
    rule: "my-6",
    table: "w-full min-w-[640px]",
  },
  narrow: {
    h1: "text-lg mt-6 mb-2.5",
    h2: "text-base mt-5 mb-2",
    h3: "text-[15px] mt-4 mb-1.5",
    body: "text-sm",
    list: "text-sm space-y-1",
    block: "my-3",
    code: "text-xs",
    gap: "mb-3",
    listIndent: "ml-5",
    rule: "my-5",
    table: "w-full",
  },
  compact: {
    h1: "text-base mt-4 mb-2",
    h2: "text-sm mt-3 mb-1.5",
    h3: "text-sm mt-2 mb-1",
    body: "text-xs",
    list: "text-xs space-y-1",
    block: "my-2",
    code: "text-xs",
    gap: "mb-2",
    listIndent: "ml-4",
    rule: "my-3",
    table: "w-full",
  },
};

const StreamingContext = createContext(false);

function MarkdownCode({
  className,
  children,
  node: _node,
  compact,
  ...props
}: ComponentPropsWithoutRef<"code"> & { node?: unknown; compact: boolean }) {
  const streaming = useContext(StreamingContext);
  const declaredLanguage = className?.match(/language-([^\s]+)/)?.[1];
  const rawCode = String(children ?? "");
  const isBlock = Boolean(declaredLanguage) || rawCode.includes("\n");
  if (isBlock) {
    const language = declaredLanguage ?? "text";
    const code = rawCode.replace(/\n$/, "");
    if (language === "mermaid") {
      const source = <pre><code>{code}</code></pre>;
      return (
        <CodeFrame code={code} language={language} compact={compact}>
          {streaming ? source : <Suspense fallback={source}><MermaidDiagram chart={code} /></Suspense>}
        </CodeFrame>
      );
    }
    return <HighlightedCodeBlock code={code} language={language} compact={compact} streaming={streaming} />;
  }
  // 0.85em, relative: Geist Mono runs wider and taller than Geist at the
  // same nominal size, so 1em mono inside 16px sans reads oversized.
  // Wraps at spaces only; an identifier splits only when it alone is wider
  // than the line (overflow-wrap), never mid-name to fill one (no break-all).
  return (
    <code
      className="whitespace-normal rounded px-1 py-0.5 bg-[var(--color-bg-inset)] text-[var(--color-text-primary)] text-[0.85em] font-mono [overflow-wrap:break-word] [box-decoration-break:clone]"
      {...props}
    >
      {children}
    </code>
  );
}

/** Renders one link in place of the default new-tab anchor. */
export type MarkdownLinkRenderer = (href: string, children: ReactNode) => ReactNode;

function buildComponents(s: Scale, measure: string, renderLink?: MarkdownLinkRenderer): Components {
  const compact = s.body !== "text-base";
  return {
    h1: ({ children }) => (
      <h1
        className={`${s.h1} ${measure} font-semibold text-[var(--color-text-primary)] [overflow-wrap:anywhere]`}
      >
        {children}
      </h1>
    ),
    h2: ({ children }) => (
      <h2
        className={`${s.h2} ${measure} font-semibold text-[var(--color-text-primary)] [overflow-wrap:anywhere]`}
      >
        {children}
      </h2>
    ),
    h3: ({ children }) => (
      <h3
        className={`${s.h3} ${measure} font-semibold text-[var(--color-text-primary)] [overflow-wrap:anywhere]`}
      >
        {children}
      </h3>
    ),
    p: ({ children }) => (
      <p
        className={`${s.body} ${s.gap} ${measure} text-[var(--color-text-primary)] leading-relaxed [overflow-wrap:anywhere]`}
      >
        {children}
      </p>
    ),
    ul: ({ children }) => (
      <ul
        className={`list-disc ${s.listIndent} ${s.list} ${s.gap} ${measure} text-[var(--color-text-primary)] [&.contains-task-list]:ml-0 [&.contains-task-list]:list-none`}
      >
        {children}
      </ul>
    ),
    ol: ({ children }) => (
      <ol
        className={`list-decimal ${s.listIndent} ${s.list} ${s.gap} ${measure} text-[var(--color-text-primary)]`}
      >
        {children}
      </ol>
    ),
    li: ({ children, className }) => <li className={`${className ?? ""} leading-relaxed [overflow-wrap:anywhere] [&>p]:mb-1`}>{children}</li>,
    input: ({ type, node: _node, ...props }) => type === "checkbox" ? (
      <input type="checkbox" disabled className="mr-2 align-middle accent-[var(--color-accent-secondary)]" {...props} />
    ) : <input type={type} {...props} />,
    code: (props) => <MarkdownCode {...props} compact={compact} />,
    pre: ({ children }) => <>{children}</>,
    blockquote: ({ children }) => (
      <blockquote
        className={`${s.block} ${s.body} ${measure} border-l-2 border-[var(--color-border-default)] pl-4 text-[var(--color-text-secondary)] [overflow-wrap:anywhere]`}
      >
        {children}
      </blockquote>
    ),
    a: ({ href, children }) => renderLink && href ? renderLink(href, children) : (
      <a
        href={href}
        className="text-[var(--color-accent-primary)] underline underline-offset-2 [overflow-wrap:anywhere]"
        target="_blank"
        rel="noopener noreferrer"
      >
        {children}
      </a>
    ),
    table: ({ children }) => (
      <div className={`${s.block} max-w-full overflow-x-auto overscroll-x-contain border-y border-[var(--color-border-default)]`}>
        <table className={`${s.code} ${s.table} border-collapse`}>{children}</table>
      </div>
    ),
    thead: ({ children }) => (
      <thead className="border-b border-[var(--color-border-default)]">
        {children}
      </thead>
    ),
    th: ({ children }) => (
      <th scope="col" className={`text-left px-3 py-2.5 font-normal ${MICRO_LABEL}`}>
        {children}
      </th>
    ),
    tr: ({ children }) => (
      <tr className="border-t border-[var(--color-border-default)]">
        {children}
      </tr>
    ),
    td: ({ children }) => (
      <td className="px-3 py-2.5 align-top text-[var(--color-text-primary)] tabular-nums [overflow-wrap:anywhere]">
        {children}
      </td>
    ),
    strong: ({ children }) => (
      <strong className="font-semibold text-[var(--color-text-primary)]">
        {children}
      </strong>
    ),
    hr: () => (
      <hr className={`${s.rule} border-t border-[var(--color-border-default)]`} />
    ),
  };
}

/** A span of `content` (UTF-16 offsets) to mark, e.g. a figure no tool returned. */
export interface MarkdownFlag {
  start: number;
  end: number;
}

interface MdNode {
  type: string;
  value?: string;
  children?: MdNode[];
  position?: { start: { offset?: number }; end: { offset?: number } };
  data?: object;
}

const FLAG_CLASS =
  "cursor-help underline decoration-dotted decoration-[var(--color-text-tertiary)] underline-offset-4";

/** Splits text nodes at each flag. A text node whose value differs from its
 *  source (escapes, entities) cannot be mapped by offset and stays unmarked. */
function flagSpans(node: MdNode, flags: readonly MarkdownFlag[], label: string): void {
  if (!node.children) return;
  node.children = node.children.flatMap((child): MdNode[] => {
    const from = child.position?.start.offset;
    const to = child.position?.end.offset;
    if (child.type !== "text" || child.value === undefined || from === undefined || to === undefined) {
      flagSpans(child, flags, label);
      return [child];
    }
    const value = child.value;
    if (value.length !== to - from) return [child];
    const inside = flags
      .filter((f) => f.start >= from && f.end <= to && f.end > f.start)
      .sort((a, b) => a.start - b.start);
    if (!inside.length) return [child];
    const out: MdNode[] = [];
    let at = 0;
    for (const flag of inside) {
      const start = flag.start - from;
      if (start < at) continue;
      if (start > at) out.push({ type: "text", value: value.slice(at, start) });
      out.push({
        type: "flag",
        data: { hName: "span", hProperties: { className: FLAG_CLASS, title: label, "data-flagged": "" } },
        children: [
          { type: "text", value: value.slice(start, flag.end - from) },
          {
            type: "flagLabel",
            data: { hName: "span", hProperties: { className: "sr-only" } },
            children: [{ type: "text", value: ` (${label})` }],
          },
        ],
      });
      at = flag.end - from;
    }
    if (at < value.length) out.push({ type: "text", value: value.slice(at) });
    return out;
  });
}

export interface MarkdownProps {
  content: string;
  /** `narrow` for the chat dock, `compact` for chrome-sized side panels. */
  density?: MarkdownDensity;
  /** Defers expensive code/diagram rendering until the answer is complete. */
  streaming?: boolean;
  /** Fill the host column instead of capping prose at 72ch. For hosts that
   *  already set a reading width, such as the chat column. */
  fill?: boolean;
  /** Spans to mark with a dotted underline; `flagLabel` is their tooltip and
   *  screen-reader text, so the mark never rests on color alone. */
  flags?: readonly MarkdownFlag[];
  flagLabel?: string;
  /** Renders links the host owns, such as in-app links that should not open a
   *  new tab. Keep it stable (module level or memoized). */
  renderLink?: MarkdownLinkRenderer;
  /** Text written from repository content (a model's briefing): images are
   *  dropped, so a generated page never loads a remote image. */
  untrusted?: boolean;
}

const REMARK_PLUGINS = [remarkGfm];
const UNTRUSTED_DROPPED = ["img"];

export function Markdown({
  content,
  density = "reading",
  streaming = false,
  fill = false,
  flags,
  flagLabel = "Flagged",
  renderLink,
  untrusted = false,
}: MarkdownProps) {
  const measure = density === "reading" && !fill ? "max-w-[72ch]" : "max-w-full";
  const components = useMemo(
    () => buildComponents(SCALES[density], measure, renderLink),
    [density, measure, renderLink],
  );
  const remarkPlugins = useMemo(
    () =>
      flags?.length
        ? [...REMARK_PLUGINS, () => (tree: MdNode) => flagSpans(tree, flags, flagLabel)]
        : REMARK_PLUGINS,
    [flags, flagLabel],
  );
  return (
    <StreamingContext.Provider value={streaming}>
      <ReactMarkdown
        remarkPlugins={remarkPlugins}
        components={components}
        {...(untrusted ? { disallowedElements: UNTRUSTED_DROPPED } : {})}
      >
        {content}
      </ReactMarkdown>
    </StreamingContext.Provider>
  );
}

/**
 * @deprecated Use `Markdown`. Kept because `@repowise-dev/ui/chat/chat-markdown`
 * is imported by the hosted frontend in several places.
 */
export const ChatMarkdown = Markdown;
export type ChatMarkdownDensity = MarkdownDensity;
