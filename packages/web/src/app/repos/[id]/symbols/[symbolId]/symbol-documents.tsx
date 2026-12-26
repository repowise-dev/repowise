"use client";

import Link from "next/link";
import { useTranslations } from "next-intl";
import useSWR from "swr";
import { fileEntityPath } from "@repowise-dev/ui/shared/entity";
import { Button } from "@repowise-dev/ui/ui/button";
import { getSymbolDocuments } from "@/lib/api/symbols";

type Props = { repoId: string; symbolId: string };

export function SymbolDocuments({ repoId, symbolId }: Props) {
  const t = useTranslations("symbols.documents");
  const common = useTranslations("common");
  const { data, error, isValidating, mutate } = useSWR(
    ["symbol-documents", repoId, symbolId],
    () => getSymbolDocuments(repoId, symbolId),
    { shouldRetryOnError: false },
  );

  return (
    <section aria-labelledby="symbol-documents" className="space-y-2 text-sm text-[var(--color-text-secondary)]">
      <h2 id="symbol-documents" className="font-medium text-[var(--color-text-primary)]">
        {t("title")}
      </h2>
      {error && !isValidating ? (
        <div role="alert" className="flex items-center gap-2">
          {t("error")}
          <Button variant="outline" size="sm" onClick={() => void mutate()}>
            {common("retry")}
          </Button>
        </div>
      ) : !data || isValidating ? (
        <p role="status">{common("loading")}</p>
      ) : data.unavailable ? (
        <p role="status">{t("unavailable")}</p>
      ) : !data.documents.length ? (
        <p role="status">{t("empty")}</p>
      ) : (
        <>
          <ul className="divide-y divide-[var(--color-border-default)]">
            {data.documents.map(({ file_path, line, section, matched_token }) => {
              const href = fileEntityPath(`/repos/${repoId}`, file_path);
              const lineLabel = t("line", { line });
              return (
                <li key={file_path} className="flex flex-wrap items-baseline gap-x-3 gap-y-1 py-2 text-xs">
                  <Link
                    className="break-all font-mono text-[var(--color-accent-primary)] hover:underline"
                    href={href}
                    prefetch={false}
                  >
                    {file_path}
                  </Link>
                  <Link
                    className="text-[var(--color-accent-primary)] hover:underline"
                    href={`${href}?line=${line}`}
                    prefetch={false}
                    aria-label={`${lineLabel} ${file_path}`}
                  >
                    {lineLabel}
                  </Link>
                  {section && <span className="[overflow-wrap:anywhere]">{section}</span>}
                  <code className="break-all rounded bg-[var(--color-bg-elevated)] px-1.5 py-0.5">{matched_token}</code>
                </li>
              );
            })}
          </ul>
          {data.truncated && <p>{t("truncated", { count: data.documents.length })}</p>}
        </>
      )}
    </section>
  );
}
