/**
 * The model-written briefing as data: its sections, its citations, and one
 * line that previews a section.
 */
import { breaksLine, refFor, shapeText, type Briefing, type BriefingText } from "./change-briefing-model";

type SectionKind = "short" | "different" | "shape" | "break" | "keep" | "other";

export interface BriefingSection {
  /** The heading as written, or null for text before the first heading. */
  title: string | null;
  /** Which of the prompt's fixed sections this is; set once, so a translated title keeps its role. */
  kind: SectionKind;
  /** URL value for `?briefing=`: the heading in kebab case. */
  slug: string;
  body: string;
}

function slugOf(title: string): string {
  return title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "section";
}

/** Which of the prompt's fixed sections this is, by its heading. */
function sectionKind(title: string | null): SectionKind {
  const h = (title ?? "").toLowerCase();
  if (h.startsWith("the short version")) return "short";
  if (h.startsWith("what is different")) return "different";
  if (h.startsWith("shape of the code")) return "shape";
  if (h.startsWith("might break")) return "break";
  if (h.startsWith("keep in mind")) return "keep";
  return "other";
}

/** The prose cut at its `## ` headings, in order. Prose with no headings is one untitled section. */
export function briefingSections(prose: string): BriefingSection[] {
  const sections: BriefingSection[] = [];
  const used = new Set<string>();
  let title: string | null = null;
  let lines: string[] = [];
  let fenced = false;
  const flush = () => {
    const body = lines.join("\n").trim();
    if (title === null && !body) return;
    // Two headings that read alike still get their own anchor.
    const base = title ? slugOf(title) : "top";
    let slug = base;
    for (let n = 2; used.has(slug); n++) slug = `${base}-${n}`;
    used.add(slug);
    sections.push({ title, slug, body, kind: sectionKind(title) });
  };
  for (const line of prose.split("\n")) {
    if (/^\s*(```|~~~)/.test(line)) fenced = !fenced;
    const m = fenced ? null : /^##\s+(.+?)\s*$/.exec(line);
    if (m) {
      flush();
      title = m[1] ?? "";
      lines = [];
    } else lines.push(line);
  }
  flush();
  return sections;
}

/** The sections with a might-break section always present: the facts show even if the prose left it out. */
export function withBreakSection(sections: BriefingSection[], title: string): BriefingSection[] {
  if (sections.some((s) => s.kind === "break")) return sections;
  const at = sections.findIndex((s) => s.kind === "keep");
  const added: BriefingSection = { title, slug: "might-break-for-you", body: "", kind: "break" };
  return at < 0 ? [...sections, added] : [...sections.slice(0, at), added, ...sections.slice(at)];
}

// ── Citations ───────────────────────────────────────────────────────────────

/** The href a cited change becomes in the prose, read back by the link renderer. */
const CITE_PREFIX = "#change=";
/** A change id: one of the server's kinds (`_ID_PREFIX` in `changes/reconstruct.py`), then a number or sha. `node-18` is a word. */
const ID = "(?:pr|cl|change|commit|merge)-(?=[A-Za-z._-]*[0-9])[0-9A-Za-z._-]+";
const CITATION_TEXT = new RegExp(`^${ID}$`);
/** One bracket of cited ids: `[pr-12]`, or several as `[pr-12, pr-13]`. */
const ID_LIST = `\\[${ID}(?:\\s*[,;]\\s*${ID})*\\]`;
const CITATION = `${ID_LIST}(?:\\([^)]*\\))?`;
/** Citations that follow one another: "[pr-1], [pr-2] and [pr-3]". */
const CITATION_RUN = `${CITATION}(?:\\s*(?:[,;]\\s*)?(?:(?:and|or|&)\\s+)?${CITATION})*`;
/** A run in brackets of its own is an aside, whatever it stands beside. */
const CITED_ASIDE = `\\s*\\((?:see\\s+)?${CITATION_RUN}\\)`;
/** Words before a citation that need it to finish the phrase: "Notable ones: [pr-1]", "the work in [pr-2]". */
const NEEDS_WHAT_FOLLOWS =
  /(?:^|[:,;(\u2013\u2014-]|(?:^|\s)(?:a|about|after|against|among|an|and|are|as|before|between|but|by|for|from|in|including|into|is|like|of|on|or|over|per|see|since|than|the|through|to|under|until|via|was|were|with|within|without))$/i;

/** The ids one bracket cites, in order. */
function idsIn(list: string): string[] {
  return list.slice(1, list.indexOf("]")).split(/\s*[,;]\s*/);
}

/** Fenced blocks and code spans, captured so `split` keeps them. */
const CODE = /(```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|`[^`\n]*`)/;

/** The prose with each cited change id (`[pr-12]`, `[pr-12, pr-13]`) outside code turned into a link `citedId` reads back. */
export function linkCitations(prose: string): string {
  const link = (list: string) =>
    idsIn(list)
      .map((id) => `[${id}](${CITE_PREFIX}${encodeURIComponent(id)})`)
      .join(", ");
  // `split` puts the code at the odd places.
  return prose
    .split(CODE)
    .map((part, i) => (i % 2 ? part : part.replace(new RegExp(`${ID_LIST}(?!\\()`, "g"), link)))
    .join("");
}

/** The change id a prose link cites, or null for any other link. */
export function citedId(href: string): string | null {
  if (!href.startsWith(CITE_PREFIX)) return null;
  const raw = href.slice(CITE_PREFIX.length);
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

/** Whether a link's text is a bare citation (`pr-12`), which is never shown raw. */
export function isCitationText(text: unknown): text is string {
  return typeof text === "string" && CITATION_TEXT.test(text);
}

// ── Previews ────────────────────────────────────────────────────────────────

/** Emphasis and heading marks, outside code: an underscore inside a word (`max_size`), `#12` and `C#` stay. */
function stripMarks(text: string): string {
  return text.replace(/\*/g, "").replace(/(^|\s)#+(?=\s)/g, "$1").replace(/(^|[^\w])_+(?=\w)|(?<=\w)_+(?=[^\w]|$)/g, "$1");
}

/** Plain text of markdown, citations and links removed. Code spans keep their text as written. */
export function plainText(md: string): string {
  return md
    .replace(/^\s*>+\s?/gm, "")
    .replace(new RegExp(CITED_ASIDE, "g"), "")
    .replace(new RegExp(CITATION_RUN, "g"), "")
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .split(/(`[^`]*`)/)
    .map((part) => (part.startsWith("`") && part.endsWith("`") && part.length > 1 ? part.slice(1, -1) : stripMarks(part)))
    .join("")
    .replace(/`/g, "")
    .replace(/\s+([.,;:])/g, "$1")
    .replace(/\s+/g, " ")
    .trim();
}

/** Whether `md` still reads whole once `plainText` has taken its citations out. */
function readsWithoutCitations(md: string): boolean {
  const text = md.replace(new RegExp(CITED_ASIDE, "g"), "");
  for (const run of text.matchAll(new RegExp(CITATION_RUN, "g"))) {
    if (NEEDS_WHAT_FOLLOWS.test(plainText(text.slice(0, run.index)))) return false;
  }
  return !/^$|:$/.test(plainText(md));
}

const sentencesOf = (text: string) => text.split(/(?<=[.!?])\s+/);

/**
 * One line for a section: the first of its bullets or sentences that reads
 * whole without its citations. When every one leans on them, the first with
 * its citations written as refs; empty when a ref is not known.
 */
function gistOf(units: string[], b: Briefing): string {
  const sentences = units.flatMap(sentencesOf);
  const whole = [...units, ...sentences].find(readsWithoutCitations);
  if (whole !== undefined) return plainText(whole);
  let known = true;
  const named = (sentences[0] ?? "").replace(new RegExp(CITATION, "g"), (cited) =>
    idsIn(cited)
      .map((id) => {
        const ref = refFor(b, id);
        known &&= ref !== null;
        return ref;
      })
      .join(", "),
  );
  return known ? plainText(named) : "";
}

/** One index row: a count and a one-line gist. The might-break and shape rows read the facts, never the prose. */
export function sectionRow(section: BriefingSection, b: Briefing, text: BriefingText): { count: string; gist: string } {
  // The line says the count with how much was checked; alone it would read as final.
  if (section.kind === "break") return { count: "", gist: breaksLine(b, text) };
  if (section.kind === "shape") return { count: "", gist: shapeText(b, text) };
  const lines = section.body.split("\n");
  if (section.kind === "different") {
    const themes = lines
      .filter((l) => /^###\s+/.test(l))
      .map((l) => plainText(l.replace(/^###\s+/, "")))
      .filter(Boolean);
    if (themes.length) return { count: text("sectionThemes", { count: themes.length }), gist: themes.join(" · ") };
  }
  const bullets = lines.filter((l) => /^\s*[-*]\s+/.test(l)).map((l) => l.replace(/^\s*[-*]\s+/, ""));
  if (bullets.length > 1) {
    const more = text("gistMore", { count: bullets.length - 1 });
    return { count: text("sectionItems", { count: bullets.length }), gist: `${gistOf(bullets, b)} ${more}`.trim() };
  }
  if (bullets.length) return { count: "", gist: gistOf(bullets, b) };
  const prose = lines.filter((l) => l.trim() && !l.startsWith("#")).join(" ");
  return { count: "", gist: gistOf(sentencesOf(prose), b) };
}
