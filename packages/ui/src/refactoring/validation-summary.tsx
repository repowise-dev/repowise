import type { RecommendationValidation, ValidationBasis } from "@repowise-dev/types/refactoring";
import { formatNumber } from "../lib/format";

const BASIS_LABEL: Record<ValidationBasis, string> = {
  measured: "Measured coverage",
  inferred: "Inferred reachability",
  mixed: "Mixed evidence",
  unknown: "Validation gap",
};

export interface ValidationSummaryProps {
  validation?: RecommendationValidation | undefined;
  fileHref?: ((path: string, line?: number | null) => string | undefined) | undefined;
  /** Paths the surface already prints, left out of the affected paths here. */
  listed?: readonly string[] | undefined;
}

export function ValidationSummary({ validation, fileHref, listed = [] }: ValidationSummaryProps) {
  if (!validation) {
    return (
      <p className="text-sm text-[var(--color-text-tertiary)]">
        Validation detail is unavailable from this older server.
      </p>
    );
  }
  const affected = validation.affected_files.filter((path) => !listed.includes(path));
  const basis = BASIS_LABEL[validation.basis] ?? validation.basis;
  return (
    <div className="space-y-4">
      <div>
        <p className="text-sm text-[var(--color-text-secondary)]">
          <span className="font-medium text-[var(--color-text-primary)]">{basis}</span>
          {validation.via ? ` via ${validation.via.replace("-", " ")}` : ""}.{" "}
          {formatNumber(validation.total)} guarding test
          {validation.total === 1 ? "" : "s"}
          {validation.truncated ? `; ${formatNumber(validation.tests.length)} shown.` : "."}
        </p>
        {validation.basis === "unknown" ? (
          <p className="mt-1 text-xs text-[var(--color-text-tertiary)]">
            {validation.prerequisite ??
              "No measured or inferred guarding test was found. Treat this as explicit validation work."}
          </p>
        ) : null}
      </div>

      {validation.tests.length > 0 ? (
        <ul className="divide-y divide-[var(--color-border-default)] border-y border-[var(--color-border-default)]">
          {validation.tests.map((test) => {
            const reason = validation.reasons?.[test];
            return (
              <li key={test} className="py-2">
                <span className="block break-all font-mono text-xs text-[var(--color-text-secondary)]">
                  {test}
                </span>
                {reason ? (
                  <span className="mt-0.5 block text-xs text-[var(--color-text-tertiary)]">
                    {reason}
                  </span>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : null}

      {affected.length > 0 ? (
        <div>
          <h5 className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
            Affected paths
          </h5>
          <ul className="mt-1.5 space-y-1">
            {affected.map((path) => {
              const href = fileHref?.(path, null);
              return (
                <li
                  key={path}
                  className="break-all font-mono text-xs text-[var(--color-text-secondary)]"
                >
                  {href ? (
                    <a
                      href={href}
                      className="underline-offset-2 hover:text-[var(--color-text-primary)] hover:underline"
                    >
                      {path}
                    </a>
                  ) : (
                    path
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}

      {validation.commands.length > 0 ? (
        <div>
          <h5 className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
            Suggested commands
          </h5>
          <div className="mt-1.5 space-y-1.5">
            {validation.commands.map((command) => (
              <code
                key={command}
                className="block whitespace-pre-wrap break-all font-mono text-xs text-[var(--color-text-primary)]"
              >
                {command}
              </code>
            ))}
          </div>
          {validation.truncated ? (
            <p className="mt-2 text-xs text-[var(--color-text-tertiary)]">
              The command is widened so capped display rows do not become a narrower validation run.
            </p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
