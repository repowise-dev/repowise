import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import type { ConformanceReport } from "@repowise-dev/api-client/types";
import { OverviewSection } from "@repowise-dev/ui/overview";

/** How many rules have a name that matches no service, so they have no effect. */
export function emptyRules(report: ConformanceReport | null): number {
  return new Set(report?.empty_matchers?.map((m) => m.where)).size;
}

/** The rule itself: the CLI puts it in a sentence that starts with the word. */
const ruleOf = (where: string) => where.replace(/^Rule /, "");

/** A rule that is declared twice, or has one name on both sides, is said once. */
const distinct = <T,>(rows: T[] | null | undefined): T[] => [...new Map(rows?.map((row) => [JSON.stringify(row), row])).values()];

const name = (chunks: ReactNode) => <code className="font-mono text-[var(--color-text-primary)]">{chunks}</code>;

/** One finding: the rule it is in, what is wrong, and the server's own words, which are in English. */
function Row({ rule, children, detail }: { rule?: string; children: ReactNode; detail?: string }) {
  return (
    <li className="py-3.5 [overflow-wrap:anywhere]">
      <p className="text-sm text-[var(--color-text-primary)]">{children}</p>
      {rule && <p className="mt-1 font-mono text-xs text-[var(--color-text-secondary)]">{rule}</p>}
      {detail && (
        <p lang="en" className="mt-1 text-xs text-[var(--color-text-secondary)]">
          {detail}
        </p>
      )}
    </li>
  );
}

/** The names in the declared rules that match no service, or that a service had before it was renamed. */
export function RuleNames({ report }: { report: ConformanceReport }) {
  const t = useTranslations("conformance.ruleNames");
  const empty = distinct(report.empty_matchers);
  const renamed = distinct(report.renamed_matchers);
  const changes = report.pattern_changes ?? [];
  const unread = report.matchers_not_checked;
  if (!empty.length && !renamed.length && !changes.length && !unread) return null;
  return (
    <OverviewSection title={t("title")} description={t("description")}>
      <ul className="m-0 list-none divide-y divide-[var(--color-border-default)] border-t border-[var(--color-border-default)] p-0">
        {empty.map((m) => (
          <Row key={`${m.where}:${m.matcher}`} rule={ruleOf(m.where)}>
            {t.rich("empty", { matcher: m.matcher, name })}
            {m.suggestion && <> {t.rich("suggestion", { suggestion: m.suggestion, name })}</>}
          </Row>
        ))}
        {unread && <Row detail={unread}>{t("notChecked")}</Row>}
        {renamed.map((m) => (
          <Row key={`${m.where}:${m.matcher}`} rule={ruleOf(m.where)} detail={m.message.replace(`${m.where}: `, "")}>
            {t.rich(m.covers === "earlier" ? "renamed" : "renamedUnsure", { matcher: m.matcher, suggestion: m.suggestion, name })}
          </Row>
        ))}
        {changes.map((line) => (
          <Row key={line} detail={line}>
            {t("patternChanged")}
          </Row>
        ))}
      </ul>
    </OverviewSection>
  );
}
