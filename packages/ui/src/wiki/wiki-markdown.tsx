"use client";

import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Components } from "react-markdown";
import { MermaidDiagram } from "./mermaid-diagram";
import { Fragment, useState, useEffect, useMemo } from "react";
import { Copy, Check } from "lucide-react";
import { cn } from "../lib/cn";
import {
  buildAnchorIndex,
  type WikiLinkKind,
  type WikiLinkRef,
} from "./wiki-links-types";
import {
  buildPathIndex,
  elidePath,
  resolvePath,
  type PathIndex,
  type PathIndexablePage,
} from "./path-index";
import { INLINE_LINK } from "../shared/link-styles";

/**
 * Resolves an inline backtick ref to an internal wiki page href, or null
 * when the ref doesn't map to a known page (renders as a plain code span).
 */
type WikiLinkLookup = (anchor: string) => { href: string; kind: WikiLinkKind } | null;

/** The two ways prose points at a page: a code reference, or its name in bold. */
interface WikiLinkLookups {
  code: WikiLinkLookup;
  name: WikiLinkLookup;
}

type WikiLinkComponent = React.ElementType<{
  href: string;
  className?: string;
  title?: string;
  children: React.ReactNode;
}>;

/** A path or signature that wraps where code reads on: after `/`, `<` or `(`, never inside `->`. */
function CodeBreaks({ text }: { text: string }) {
  return text.split(/(->)|(?<=[/<(])(?=[\w[.])/).map((part, i) =>
    part === "->" ? (
      <span key={i} className="whitespace-nowrap">
        {part}
      </span>
    ) : part ? (
      <Fragment key={i}>
        {i > 0 ? <wbr /> : null}
        {part}
      </Fragment>
    ) : null,
  );
}

function slugify(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^\w\s-]/g, "")
    .replace(/\s+/g, "-");
}

function ClientCodeBlock({ code, language }: { code: string; language: string }) {
  const [copied, setCopied] = useState(false);
  const [html, setHtml] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    import("shiki")
      .then(({ codeToHtml }) =>
        // Dual themes: tokens carry --shiki-light/--shiki-dark CSS vars and
        // globals.css picks one per theme (see ".shiki span" rules there).
        codeToHtml(code, {
          lang: language as never,
          themes: { light: "github-light", dark: "vesper" },
          defaultColor: false,
        }),
      )
      .then((result) => {
        if (!cancelled) setHtml(result);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [code, language]);

  async function copy() {
    await navigator.clipboard.writeText(code);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  }

  return (
    // The code well and nothing else: the copy button shows on hover or focus,
    // and always where there is no hover (touch).
    <div className="group relative my-5 rounded-md bg-[var(--color-bg-inset)]">
      <button
        type="button"
        onClick={copy}
        className={cn(
          "absolute top-1.5 right-1.5 z-10 rounded bg-[var(--color-bg-inset)] p-1.5 text-[var(--color-text-tertiary)] opacity-0 transition-opacity",
          "hover:text-[var(--color-text-primary)] group-hover:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100",
        )}
        aria-label={copied ? "Copied" : "Copy code"}
      >
        {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
      </button>
      {html ? (
        <div
          className={cn(CODE_WELL, "[&>pre]:m-0 [&>pre]:bg-transparent!")}
          dangerouslySetInnerHTML={{ __html: html /* shiki output; repowise-security-ignore: unsafe_inner_html */ }}
        />
      ) : (
        <pre className={cn(CODE_WELL, "text-[var(--color-text-primary)]")}>
          <code>{code}</code>
        </pre>
      )}
    </div>
  );
}

/**
 * The one reading style: every wiki page, the file page's docs tab and
 * rendered repository Markdown. Sizes are the design language's reading
 * ladder (body 16, list 15.5, h2 24, h3 20), written out because the
 * `text-base` / `text-2xl` utilities carry the denser product scale.
 */
const HEADING =
  "font-serif font-semibold tracking-tight text-[var(--color-text-primary)] text-balance [overflow-wrap:anywhere] scroll-mt-16 first:mt-0";
// A loose list wraps each item in a paragraph; the item sets the rhythm, not that paragraph.
const LIST =
  "mb-5 space-y-1.5 text-[0.96875rem] leading-[1.65] text-[var(--color-text-secondary)] marker:text-[var(--color-text-tertiary)] [&_ol]:mt-1.5 [&_ol]:mb-0 [&_ul]:mt-1.5 [&_ul]:mb-0 [&>li>p]:mb-2 [&>li>p]:text-[length:inherit] [&>li>p]:leading-[inherit] [&>li>p:last-child]:mb-0";
const CODE_WELL = "overflow-x-auto p-4 font-mono text-[0.875rem] leading-[1.6]";

function buildComponents(
  resolve: WikiLinkLookups | null,
  LinkComponent: WikiLinkComponent,
  pathIndex: PathIndex,
  buildPathHref: ((pageId: string) => string) | undefined,
  mermaidSecurity: "strict" | "loose" = "loose",
): Components {
  const Link = LinkComponent;
  return {
  h1: ({ children }) => {
    const text = typeof children === "string" ? children : extractText(children);
    const id = slugify(text);
    return (
      <h1 id={id} className={cn(HEADING, "mt-10 mb-4 text-[1.875rem] leading-tight")}>
        {children}
      </h1>
    );
  },
  h2: ({ children }) => {
    const text = typeof children === "string" ? children : extractText(children);
    const id = slugify(text);
    return (
      <h2 id={id} className={cn(HEADING, "mt-10 mb-3 text-[1.5rem] leading-[1.3]")}>
        {children}
      </h2>
    );
  },
  h3: ({ children }) => {
    const text = typeof children === "string" ? children : extractText(children);
    const id = slugify(text);
    return (
      <h3 id={id} className={cn(HEADING, "mt-7 mb-2 text-[1.25rem] leading-[1.35]")}>
        {children}
      </h3>
    );
  },
  // Below h3 the outline is done: plain weight in the body face, so a deep
  // heading in a quoted document still reads as one.
  h4: ({ children }) => (
    <h4 className="mt-6 mb-1.5 text-[1rem] font-semibold text-[var(--color-text-primary)] scroll-mt-16">
      {children}
    </h4>
  ),
  p: ({ children }) => (
    <p className="mb-4 text-[1rem] leading-[1.7] text-[var(--color-text-secondary)]">
      {children}
    </p>
  ),
  ul: ({ children }) => (
    <ul className={cn(LIST, "ml-4 list-disc")}>
      {children}
    </ul>
  ),
  ol: ({ children }) => (
    <ol className={cn(LIST, "ml-6 list-decimal")}>
      {children}
    </ol>
  ),
  li: ({ children }) => <li>{children}</li>,
  code: ({ className, children, ...props }) => {
    const langMatch = className?.match(/language-(\w+)/);
    const lang = langMatch?.[1];
    const isBlock = !!lang;

    if (isBlock) {
      const code = typeof children === "string" ? children : String(children ?? "");
      const trimmed = code.replace(/\n$/, "");

      if (lang === "mermaid") {
        return <MermaidDiagram chart={trimmed} securityLevel={mermaidSecurity} flush />;
      }

      return <ClientCodeBlock code={trimmed} language={lang} />;
    }

    // Inline code. Two states, and they have to look different:
    //
    //   live: resolves to a page in this wiki. Primary ink and an underline,
    //         the underline firms up on hover.
    //   dead: nothing behind it. Plain mono in the ink of the text around it.
    //
    // No ground on either: a paragraph that names six files read as a row of
    // filled boxes.
    const text = typeof children === "string" ? children : extractText(children);
    const anchor = text.trim();
    // The interlinker's own resolutions win — it can resolve symbols and page
    // titles, which the path index deliberately does not attempt.
    const linked = resolve?.code(anchor) ?? null;
    const viaPath = linked ? null : resolvePath(pathIndex, anchor);
    const href = linked?.href ?? (viaPath ? buildPathHref?.(viaPath.pageId) : undefined);

    if (href) {
      const full = viaPath?.path ?? anchor;
      const { head, tail } = elidePath(full);
      return (
        <Link
          href={href}
          title={full}
          className={cn(INLINE_LINK, "text-[0.85em] font-mono [overflow-wrap:anywhere]")}
        >
          {head ? (
            <>
              <span className="text-[var(--color-text-tertiary)]">
                <CodeBreaks text={head} />
              </span>
              <wbr />
              <CodeBreaks text={tail} />
            </>
          ) : typeof children === "string" ? (
            <CodeBreaks text={children} />
          ) : (
            children
          )}
        </Link>
      );
    }

    return (
      <code
        className="text-[0.85em] font-mono [overflow-wrap:anywhere]"
        {...props}
      >
        {typeof children === "string" ? <CodeBreaks text={children} /> : children}
      </code>
    );
  },
  pre: ({ node, children }) => {
    const first = node?.children[0];
    const classes = first?.type === "element" ? first.properties.className : undefined;
    // Same test as `code`, so a fence `code` treats as inline (```{r}) still
    // gets a pre. A fence without a language (ASCII diagrams, shell output)
    // would otherwise lose its line breaks to the inline-code style.
    const hasLanguage =
      Array.isArray(classes) && classes.some((c) => /^language-\w/.test(String(c)));
    if (hasLanguage) return <>{children}</>;
    return (
      <pre
        className={cn(
          "my-5 rounded-md bg-[var(--color-bg-inset)] text-[var(--color-text-primary)] [&>code]:text-[length:inherit] [&>code]:[overflow-wrap:normal]",
          CODE_WELL,
        )}
      >
        {children}
      </pre>
    );
  },
  blockquote: ({ children }) => (
    <blockquote
      className="my-5 border-l border-[var(--color-border-hover)] pl-4 [&>:last-child]:mb-0"
    >
      {children}
    </blockquote>
  ),
  table: ({ children }) => (
    <div className="my-5 overflow-x-auto">
      <table className="w-full text-[0.875rem] leading-normal">{children}</table>
    </div>
  ),
  thead: ({ children }) => (
    <thead className="border-b border-[var(--color-border-hover)]">{children}</thead>
  ),
  th: ({ children }) => (
    <th className="py-2 pr-6 text-left align-bottom text-xs font-medium text-[var(--color-text-tertiary)] last:pr-0">
      {children}
    </th>
  ),
  tr: ({ children }) => (
    <tr className="border-t border-[var(--color-table-divider)] first:border-t-0">
      {children}
    </tr>
  ),
  td: ({ children }) => (
    <td className="py-2 pr-6 align-top text-[var(--color-text-secondary)] last:pr-0">
      {children}
    </td>
  ),
  hr: () => <hr className="my-6 border-[var(--color-border-default)]" />,
  a: ({ href, children }) => (
    <a
      href={href}
      className={cn(INLINE_LINK, "[overflow-wrap:anywhere]")}
      target="_blank"
      rel="noopener noreferrer"
    >
      {children}
    </a>
  ),
  strong: ({ node, children }) => {
    const name = extractText(children).trim();
    const linked = node?.properties.dataPlain ? null : resolve?.name(name);
    return (
      <strong className="font-semibold text-[var(--color-text-primary)]">
        {linked ? (
          // The name as text: a code span in it could be a link of its own.
          <Link
            href={linked.href}
            className={INLINE_LINK}
          >
            {name}
          </Link>
        ) : (
          children
        )}
      </strong>
    );
  },
  };
}

/** The part of a parsed page that `markPlainNames` reads. */
interface TextNode {
  type: string;
  tagName?: string;
  value?: string;
  properties?: Record<string, unknown>;
  children?: TextNode[];
}

/**
 * Marks the bold names that get no link: one that already sits in a link, and
 * one that its section has said before, so running text links a page once.
 * Lists and tables are looked up, not read through: each name there keeps its link.
 */
function markPlainNames() {
  return (tree: TextNode) => {
    let said = new Set<string>();
    const textOf = (node: TextNode): string => node.value ?? (node.children ?? []).map(textOf).join("");
    const visit = (node: TextNode, prose: boolean, linked = false) => {
      if (node.tagName === "strong") {
        const name = textOf(node).trim();
        if (linked || (prose && said.has(name))) node.properties = { ...node.properties, dataPlain: true };
        said.add(name);
        return;
      }
      const looked = /^(ul|ol|table)$/.test(node.tagName ?? "");
      for (const child of node.children ?? []) visit(child, prose && !looked, linked || node.tagName === "a");
    };
    for (const block of tree.children ?? []) {
      if (/^h[1-6]$/.test(block.tagName ?? "")) said = new Set();
      else visit(block, block.tagName === "p" || block.tagName === "blockquote");
    }
  };
}

const REHYPE_PLUGINS = [markPlainNames];

function extractText(node: unknown): string {
  if (typeof node === "string") return node;
  if (Array.isArray(node)) return node.map(extractText).join("");
  if (node && typeof node === "object" && "props" in node) {
    const props = (node as { props?: { children?: unknown } }).props;
    return extractText(props?.children);
  }
  return "";
}

interface WikiMarkdownProps {
  /**
   * The repository's own Markdown, not a generated page: diagrams render in
   * Mermaid's strict mode, images show their alt text (`/file-content` serves
   * text only).
   */
  repositoryFile?: boolean;
  content: string;
  /**
   * Resolved forward links for this page (``page.metadata.wiki_links``).
   * When provided alongside ``buildHref``, inline backtick refs and bold page
   * names that match a link anchor render as clickable internal links.
   */
  wikiLinks?: WikiLinkRef[];
  /** Maps a resolved ``{ pageId, kind }`` to an in-app href. */
  buildHref?: (pageId: string, kind: WikiLinkKind) => string;
  /** Router-aware link (e.g. Next.js ``Link``). Defaults to a plain ``<a>``. */
  LinkComponent?: WikiLinkComponent;
  /**
   * The loaded page list, used to resolve inline path refs the backend's
   * interlinking pass left unresolved. Omit it and those refs simply render
   * as plain code spans, exactly as before.
   */
  pages?: readonly PathIndexablePage[];
}

export function WikiMarkdown({
  repositoryFile = false,
  content,
  wikiLinks,
  buildHref,
  LinkComponent = "a",
  pages,
}: WikiMarkdownProps) {
  // Keyed on the page list identity: the reader loads it once per repo, so
  // this runs once rather than on every content change.
  const pathIndex = useMemo(() => buildPathIndex(pages ?? []), [pages]);

  const components = useMemo(() => {
    let resolve: WikiLinkLookups | null = null;
    if (wikiLinks && wikiLinks.length > 0 && buildHref) {
      const lookup = (names: boolean): WikiLinkLookup => {
        const index = buildAnchorIndex(wikiLinks, { names });
        return (anchor) => {
          const hit = index.get(anchor);
          return hit ? { href: buildHref(hit.pageId, hit.kind), kind: hit.kind } : null;
        };
      };
      resolve = { code: lookup(false), name: lookup(true) };
    }
    // Path hits are always file-kind by construction.
    const buildPathHref = buildHref
      ? (pageId: string) => buildHref(pageId, "file")
      : undefined;
    const renderers = buildComponents(
      resolve,
      LinkComponent,
      pathIndex,
      buildPathHref,
      repositoryFile ? "strict" : "loose",
    );
    if (repositoryFile) {
      renderers.img = ({ alt }) => <>{alt}</>;
      // A relative link or #anchor points into this repository, whose file
      // pages mirror its paths, so it opens in place. Only external links
      // get a new tab.
      const External = renderers.a ?? "a";
      renderers.a = ({ href, children }) =>
        href && !/^[a-z][a-z\d+.-]*:|^\/\//i.test(href) ? (
          <a
            href={href}
            className={cn(INLINE_LINK, "[overflow-wrap:anywhere]")}
          >
            {children}
          </a>
        ) : (
          <External href={href}>{children}</External>
        );
    }
    return renderers;
  }, [wikiLinks, buildHref, LinkComponent, pathIndex, repositoryFile]);

  // Parsing + reconciling a large markdown document is the dominant cost when a
  // page opens. Memoize the rendered tree on (content, components) so unrelated
  // parent re-renders — sidebar toggles, hover state, etc. — don't re-parse it.
  return useMemo(
    () => (
      <ReactMarkdown remarkPlugins={[remarkGfm]} rehypePlugins={REHYPE_PLUGINS} components={components}>
        {content}
      </ReactMarkdown>
    ),
    [content, components],
  );
}
