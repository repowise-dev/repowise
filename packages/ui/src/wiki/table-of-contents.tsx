"use client";

import { useEffect, useMemo, useState } from "react";
import { cn } from "../lib/cn";
import { RailLabel } from "../docs/page-name";

interface Heading {
  id: string;
  text: string;
  level: number;
}

function extractHeadings(content: string): Heading[] {
  const lines = content.split("\n");
  const headings: Heading[] = [];
  let fence: string | null = null;
  for (const line of lines) {
    // A `# comment` inside a code block is not a heading.
    const [, mark, rest = ""] = line.match(/^\s*(`{3,}|~{3,})(.*)$/) ?? [];
    if (mark && fence === null && !rest.includes("`")) {
      fence = mark;
      continue;
    }
    if (mark && fence !== null && mark.startsWith(fence) && !rest.trim()) {
      fence = null;
      continue;
    }
    if (fence !== null) continue;
    const match = line.match(/^(#{1,3})\s+(.+)$/);
    if (match && match[1] && match[2]) {
      // What the heading renders as: link text without its target, no code or bold marks.
      const text = match[2]
        .trim()
        .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
        .replace(/`|\*\*/g, "");
      const id = text
        .toLowerCase()
        .replace(/[^\w\s-]/g, "")
        .replace(/\s+/g, "-");
      headings.push({ id, text, level: match[1].length });
    }
  }
  return headings;
}

export function TableOfContents({
  content,
  label = "On this page",
}: {
  content: string;
  label?: string | undefined;
}) {
  const headings = useMemo(() => extractHeadings(content), [content]);
  const [active, setActive] = useState(-1);

  useEffect(() => {
    // The section being read is the last heading above a line near the top.
    // Read on every scroll, not by intersection: a jump passes headings that
    // never intersect.
    const update = (event?: Event) => {
      const line = window.innerHeight * 0.3;
      // Looked up once per pass, not kept: the page text can re-render.
      const onPage = new Map<string, Element[]>();
      for (const el of document.querySelectorAll("h1[id], h2[id], h3[id]")) {
        onPage.set(el.id, [...(onPage.get(el.id) ?? []), el]);
      }
      let current = 0;
      let last: Element | undefined;
      headings.forEach(({ id }, index) => {
        // Repeated headings share an id; the n-th entry is the n-th element.
        const el = onPage.get(id)?.shift();
        if (!el) return;
        last = el;
        if (el.getBoundingClientRect().top <= line) current = index;
      });
      const pane = event?.target === document ? document.scrollingElement : event?.target;
      // Another pane scrolled (the pages tree, a wide code block): nothing moved here.
      if (last && pane instanceof Element && !pane.contains(last)) return;
      // At the end of the page a short last section never reaches the line.
      if (
        pane instanceof Element &&
        last &&
        pane.scrollTop > 0 &&
        pane.scrollTop + pane.clientHeight >= pane.scrollHeight - 4
      ) {
        current = headings.length - 1;
      }
      setActive(current);
    };
    update();
    // Captured, because the page scrolls inside a pane and scroll does not bubble.
    document.addEventListener("scroll", update, { capture: true, passive: true });
    return () => document.removeEventListener("scroll", update, { capture: true });
  }, [headings]);

  if (headings.length < 2) return null;

  return (
    <nav aria-label={label}>
      <RailLabel>{label}</RailLabel>
      {/* Left rail: a hairline the active item's bar sits on. */}
      <ul className="border-l border-[var(--color-border-default)]">
        {/* A page can repeat a heading (two "Examples" sections, or a
            duplicated section from generation), which slugifies to the same
            id, so the list index keeps the React key unique. */}
        {headings.map(({ id, text, level }, index) => (
          <li key={`${id}-${index}`}>
            <a
              href={`#${id}`}
              className={cn(
                "block -ml-px border-l py-1 text-xs leading-snug [overflow-wrap:anywhere] transition-colors hover:text-[var(--color-text-primary)]",
                level === 1 ? "pl-3" : level === 2 ? "pl-3" : "pl-6",
                active === index
                  ? "border-[var(--color-tab-active)] font-medium text-[var(--color-text-primary)]"
                  : "border-transparent text-[var(--color-text-tertiary)]",
              )}
            >
              {text}
            </a>
          </li>
        ))}
      </ul>
    </nav>
  );
}
