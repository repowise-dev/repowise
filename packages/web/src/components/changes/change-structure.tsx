import Link from "next/link";
import { getTranslations } from "next-intl/server";
import { OverviewSection } from "@repowise-dev/ui/overview";
import type { EvidenceItem } from "@repowise-dev/types/changes";
import { apiAnchor, evidenceValueText } from "@/lib/changes";
import { HashTargetScroll } from "./hash-target-scroll";
import { INLINE_LINK } from "@repowise-dev/ui/shared/link-styles";

type Row = Record<string, unknown>;

const LINK =
  `rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] ${INLINE_LINK}`;
const HEAD = "text-[11px] font-medium uppercase tracking-wide text-[var(--color-text-tertiary)]";
const MONO = "font-mono [overflow-wrap:anywhere]";

/** The knowledge graph opened on one file; file ids are stable (`zm:F:<path>`). */
export function mapHref(repoId: string, path: string): string {
  return `/repos/${repoId}/knowledge-graph?focus=${encodeURIComponent(`zm:F:${path}`)}`;
}

/**
 * Each touched component with the first of its changed files the change did
 * not remove (a removed file is not on the map), for an "on the map" link.
 */
export function mapTargets(
  components: EvidenceItem | undefined,
  removed: ReadonlySet<string> = new Set(),
): { name: string; path: string }[] {
  if (!components || components.status === "unknown") return [];
  return (components.details as Row[]).flatMap((r) => {
    if (r.outside || typeof r.name !== "string" || !Array.isArray(r.files)) return [];
    const path = (r.files as unknown[]).map(String).find((f) => !removed.has(f));
    return path ? [{ name: r.name, path }] : [];
  });
}

function Group({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1">
      <h3 className={HEAD}>{title}</h3>
      <ul className="space-y-0.5 text-xs text-[var(--color-text-secondary)]">{children}</ul>
    </div>
  );
}

/**
 * The row's certainty: the server's, else the rule for rows stored before it
 * was written (a removal or a breaking signature is measured; any other
 * signature change is not confirmed).
 */
export function rowCertainty(r: Row): "measured" | "uncertain" {
  if (r.certainty === "measured" || r.certainty === "uncertain") return r.certainty;
  return r.change === "removed" || r.effect === "breaking" ? "measured" : "uncertain";
}

/** Public symbols the change removed or changed in a way not known to be safe. */
async function MayBreak({ rows }: { rows: Row[] }) {
  if (rows.length === 0) return null;
  const t = await getTranslations("views.changes");
  return (
    <Group title={t("structureMayBreak")}>
      {rows.map((r, i) => (
        <li
          key={`${i}-${String(r.symbol_id)}`}
          // The briefing's might-break rows link here at this row.
          id={typeof r.symbol_id === "string" ? apiAnchor(r.symbol_id) : undefined}
          tabIndex={-1}
          className="scroll-mt-24 rounded focus:outline-none target:bg-[var(--color-bg-elevated)] target:outline target:outline-1 target:outline-[var(--color-border-hover)]"
        >
          <span className={`${MONO} text-[var(--color-text-primary)]`}>{String(r.symbol_id)}</span>{" "}
          {r.change === "removed"
            ? t("structureRemoved")
            : rowCertainty(r) === "uncertain"
              ? t("structureSignatureUncertain")
              : t("structureSignature")}
          {typeof r.reason === "string" && r.reason ? `: ${r.reason}` : ""}
          {typeof r.callers === "number" && (
            <span className="text-[var(--color-text-tertiary)]">
              {" · "}
              {t("structureCallers", { count: r.callers })}
              {typeof r.guessed_callers === "number" && ` (${t("structureCallersGuessed", { count: r.guessed_callers })})`}
            </span>
          )}
        </li>
      ))}
    </Group>
  );
}

async function Files({ rows }: { rows: Row[] }) {
  if (rows.length === 0) return null;
  const t = await getTranslations("views.changes");
  return (
    <Group title={t("structureFiles")}>
      {rows.map((r) => (
        <li key={`${String(r.status)}-${String(r.path)}`}>
          <span className="text-[var(--color-text-tertiary)]">{t("structureFile", { status: String(r.status) })}</span>{" "}
          <span className={MONO}>{String(r.path)}</span>
          {typeof r.from === "string" && (
            <span className="text-[var(--color-text-tertiary)]"> ({t("structureFrom", { path: r.from })})</span>
          )}
        </li>
      ))}
    </Group>
  );
}

async function Dependencies({ rows }: { rows: Row[] }) {
  if (rows.length === 0) return null;
  const t = await getTranslations("views.changes");
  return (
    <Group title={t("structureDependencies")}>
      {rows.map((r) => (
        <li key={`${String(r.change)}-${String(r.ecosystem)}-${String(r.name)}`}>
          <span className="text-[var(--color-text-tertiary)]">{t("structureDependency", { change: String(r.change) })}</span>{" "}
          <span className={`${MONO} text-[var(--color-text-primary)]`}>{String(r.name)}</span>
          <span className="text-[var(--color-text-tertiary)]">
            {" "}· {String(r.ecosystem)}
            {r.dev ? ` · ${t("structureDev")}` : ""} · <span className={MONO}>{String(r.manifest)}</span>
          </span>
        </li>
      ))}
    </Group>
  );
}

async function Links({ rows }: { rows: Row[] }) {
  if (rows.length === 0) return null;
  const t = await getTranslations("views.changes");
  return (
    <Group title={t("structureLinks")}>
      {rows.map((r) => (
        <li key={`${String(r.from)}-${String(r.to)}`}>
          <span className="text-[var(--color-text-primary)]">
            {String(r.from_component)} → {String(r.to_component)}
          </span>
          <span className="text-[var(--color-text-tertiary)]">
            {" "}· <span className={MONO}>{String(r.from)}</span> {t("structureImports")}{" "}
            <span className={MONO}>{String(r.to)}</span>
          </span>
        </li>
      ))}
    </Group>
  );
}

/** Why a fact was not read, or where its list was cut short. */
async function Notes({ rows }: { rows: Row[] }) {
  if (rows.length === 0) return null;
  const t = await getTranslations("views.changes");
  return (
    <ul className="space-y-0.5 text-xs text-[var(--color-text-tertiary)]">
      {rows.map((r, i) => (
        <li key={`${i}-${String(r.fact)}`}>
          {t("structureNotRead", { fact: String(r.fact), reason: String(r.reason ?? "") })}
        </li>
      ))}
    </ul>
  );
}

/** Paths the change removed: they are not on the map. */
function removedPaths(item: EvidenceItem): Set<string> {
  return new Set(
    (item.details as Row[]).filter((r) => r.kind === "file" && r.status === "removed").map((r) => String(r.path)),
  );
}

async function OnTheMap({ repoId, targets }: { repoId: string; targets: { name: string; path: string }[] }) {
  if (targets.length === 0) return null;
  const t = await getTranslations("views.changes");
  return (
    <div className="space-y-1">
      <h3 className={HEAD}>{t("structureOnMap")}</h3>
      <p className="text-xs text-[var(--color-text-tertiary)]">{t("structureOnMapHint")}</p>
      <p className="flex flex-wrap gap-x-3 gap-y-1 text-xs">
        {targets.map((c) => (
          <Link key={c.name} href={mapHref(repoId, c.path)} className={LINK}>
            {c.name}
          </Link>
        ))}
      </p>
    </div>
  );
}

/**
 * What the change did to the code's shape: what may break first, then the
 * files, dependencies and links between components it added, and where its
 * components sit on the knowledge graph.
 */
export async function ChangeStructure({
  item,
  components,
  repoId,
}: {
  item: EvidenceItem;
  components: EvidenceItem | undefined;
  repoId: string;
}) {
  const t = await getTranslations("views.changes");
  const targets = mapTargets(components, removedPaths(item));
  if (item.value == null) {
    return (
      <OverviewSection title={t("detailStructure")}>
        <p className="text-xs text-[var(--color-text-tertiary)]">{evidenceValueText(t, item)}</p>
      </OverviewSection>
    );
  }
  const rows = item.details as Row[];
  const of = (kind: string) => rows.filter((r) => r.kind === kind);
  const [api, files, deps, links, notes] = [of("api"), of("file"), of("dependency"), of("link"), of("note")];
  const value = (item.value ?? {}) as Record<string, unknown>;
  // "Nothing changed" only when every fact was read: an unread one has a note instead.
  const allRead = value.dependencies != null && value.links != null && value.api != null;
  const empty = allRead && api.length + files.length + deps.length + links.length === 0;
  return (
    <OverviewSection title={t("detailStructure")} description={t("structureNote")}>
      <div className="space-y-3">
        {empty && <p className="text-xs text-[var(--color-text-secondary)]">{t("structureNothing")}</p>}
        <MayBreak rows={api} />
        {api.length > 0 && <HashTargetScroll />}
        <Files rows={files} />
        <Dependencies rows={deps} />
        <Links rows={links} />
        <OnTheMap repoId={repoId} targets={targets} />
        <Notes rows={notes} />
      </div>
    </OverviewSection>
  );
}
