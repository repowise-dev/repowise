"use client";

import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";
import useSWR from "swr";
import { AlertTriangle, CaseSensitive, FileCode, Regex, Search, WholeWord } from "lucide-react";
import { Input } from "@repowise-dev/ui/ui/input";
import { Segmented } from "@repowise-dev/ui/shared/segmented";
import { EmptyState } from "@repowise-dev/ui/shared/empty-state";
import { fileEntityPath } from "@repowise-dev/ui/shared/entity";
import { formatNumber } from "@repowise-dev/ui/lib/format";
import { cn } from "@repowise-dev/ui/lib/cn";
import { codeSearch, type CodeSearchFileHit, type CodeSearchResponse } from "@/lib/api/search";
import { ApiClientError } from "@/lib/api/client";
import { useDebounce } from "@/lib/hooks/use-debounce";

export interface SearchableRepo {
  id: string;
  name: string;
}

type Mode = "content" | "path";

interface SearchState {
  q: string;
  mode: Mode;
  regex: boolean;
  caseSensitive: boolean;
  wholeWord: boolean;
  glob: string;
  repos: string[];
}

const MIN_QUERY = 2;

function readState(params: URLSearchParams): SearchState {
  return {
    q: params.get("q") ?? "",
    mode: params.get("mode") === "path" ? "path" : "content",
    regex: params.get("regex") === "1",
    caseSensitive: params.get("case") === "1",
    wholeWord: params.get("word") === "1",
    glob: params.get("glob") ?? "",
    repos: (params.get("repos") ?? "").split(",").filter(Boolean),
  };
}

function toQueryString(s: SearchState): string {
  const p = new URLSearchParams();
  if (s.q) p.set("q", s.q);
  if (s.mode === "path") p.set("mode", "path");
  if (s.regex) p.set("regex", "1");
  if (s.caseSensitive) p.set("case", "1");
  if (s.wholeWord) p.set("word", "1");
  if (s.glob) p.set("glob", s.glob);
  if (s.repos.length) p.set("repos", s.repos.join(","));
  return p.toString();
}

/**
 * `text` with each `[start, end)` range wrapped in a <mark>. The server counts
 * offsets in Unicode code points, so slice code points, not UTF-16 units: an
 * emoji before a match would otherwise shift the mark by one.
 */
export function Highlighted({ text, ranges }: { text: string; ranges?: [number, number][] }) {
  if (!ranges?.length) return <>{text}</>;
  const chars = Array.from(text);
  const slice = (a: number, b?: number) => chars.slice(a, b).join("");
  const sorted = [...ranges].sort((a, b) => a[0] - b[0]);
  const parts: React.ReactNode[] = [];
  let cursor = 0;
  sorted.forEach(([start, end], i) => {
    if (start < cursor) return;
    if (start > cursor) parts.push(slice(cursor, start));
    parts.push(
      <mark
        key={i}
        className="rounded-[2px] bg-[var(--color-accent-primary)]/25 px-px text-[var(--color-text-primary)]"
      >
        {slice(start, end)}
      </mark>,
    );
    cursor = end;
  });
  if (cursor < chars.length) parts.push(slice(cursor));
  return <>{parts}</>;
}

function OptionToggle({
  active,
  onClick,
  label,
  children,
}: {
  active: boolean;
  onClick: () => void;
  label: string;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      aria-label={label}
      title={label}
      className={cn(
        "inline-flex h-11 w-11 items-center justify-center rounded-md border transition-colors sm:h-9 sm:w-9",
        "focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-[var(--color-focus-ring)]",
        active
          ? "border-[var(--color-accent-primary)] bg-[var(--color-accent-primary)]/15 text-[var(--color-text-primary)]"
          : "border-[var(--color-field-border)] text-[var(--color-text-tertiary)] hover:text-[var(--color-text-secondary)]",
      )}
    >
      {children}
    </button>
  );
}

function fileHref(hit: CodeSearchFileHit, line?: number): string {
  const base = fileEntityPath(`/repos/${hit.repo_id}`, hit.file_path);
  return line ? `${base}?line=${line}` : base;
}

function ResultFile({ hit }: { hit: CodeSearchFileHit }) {
  const t = useTranslations("codeSearch");
  const matches = hit.matches ?? [];
  const path = <Highlighted text={hit.file_path} ranges={hit.path_ranges} />;
  return (
    <li className="overflow-hidden rounded-md border border-[var(--color-border-default)] bg-[var(--color-bg-surface)]">
      <div className="flex min-w-0 items-center gap-2 border-b border-[var(--color-border-default)] bg-[var(--color-bg-elevated)] px-3 py-2 text-sm">
        <FileCode className="h-4 w-4 shrink-0 text-[var(--color-text-tertiary)]" aria-hidden />
        {hit.indexed ? (
          <Link
            href={fileHref(hit)}
            className="min-w-0 break-all font-mono text-[13px] text-[var(--color-text-primary)] hover:underline"
          >
            {path}
          </Link>
        ) : (
          <span
            className="min-w-0 break-all font-mono text-[13px] text-[var(--color-text-primary)]"
            title={t("notIndexed")}
          >
            {path}
          </span>
        )}
        {!hit.indexed && (
          <span className="ml-auto shrink-0 text-[11px] text-[var(--color-text-tertiary)]">
            {t("notIndexedBadge")}
          </span>
        )}
      </div>
      {matches.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full border-collapse font-mono text-[12.5px] leading-5">
            <tbody>
              {matches.map((m) => (
                <tr key={m.line} className="hover:bg-[var(--color-bg-elevated)]">
                  <td className="w-px select-none whitespace-nowrap px-3 py-0.5 text-right align-top text-[var(--color-text-tertiary)]">
                    {hit.indexed ? (
                      <Link href={fileHref(hit, m.line)} className="hover:underline">
                        {m.line}
                      </Link>
                    ) : (
                      m.line
                    )}
                  </td>
                  <td className="whitespace-pre py-0.5 pr-3 text-[var(--color-text-secondary)]">
                    <Highlighted text={m.text} ranges={m.ranges} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {hit.more_matches && (
            <p className="border-t border-[var(--color-border-default)] px-3 py-1.5 text-xs text-[var(--color-text-tertiary)]">
              {t("moreMatches")}
            </p>
          )}
        </div>
      )}
    </li>
  );
}

function groupByRepo(results: CodeSearchFileHit[]) {
  const groups: { repoId: string; repoName: string; hits: CodeSearchFileHit[] }[] = [];
  for (const hit of results) {
    const last = groups[groups.length - 1];
    if (last && last.repoId === hit.repo_id) last.hits.push(hit);
    else groups.push({ repoId: hit.repo_id, repoName: hit.repo_name, hits: [hit] });
  }
  return groups;
}

/**
 * The search state, kept in the URL. Typing is debounced; toggles apply at
 * once because the debounce restarts.
 */
function useUrlSearchState() {
  const pathname = usePathname();
  const params = useSearchParams();
  const [state, setState] = useState<SearchState>(() => readState(new URLSearchParams(params)));
  // The query string this view last wrote (or adopted). A URL change equal to
  // it is our own echo, which must not overwrite what was typed since.
  const written = useRef(params.toString());
  const debounced = useDebounce(state, 300);

  // An outside navigation (the command palette, a back button) moves the URL
  // under a mounted page; adopt it.
  const urlQs = params.toString();
  useEffect(() => {
    if (urlQs === written.current) return;
    written.current = urlQs;
    setState(readState(new URLSearchParams(urlQs)));
  }, [urlQs]);

  // Keep the search in the address bar without a navigation: `replaceState`
  // updates `useSearchParams` but does not re-render the server page (and
  // refetch the repo list) on every pause in typing.
  useEffect(() => {
    const qs = toQueryString(debounced);
    if (qs === written.current) return;
    written.current = qs;
    window.history.replaceState(window.history.state, "", qs ? `${pathname}?${qs}` : pathname);
  }, [debounced, pathname]);

  const update = useCallback(
    (patch: Partial<SearchState>) => setState((s) => ({ ...s, ...patch })),
    [],
  );
  return { state, debounced, update };
}

/** The search for the debounced state; no request below `MIN_QUERY` characters. */
function useCodeSearchResults(debounced: SearchState) {
  const query = debounced.q.trim();
  const key = query.length >= MIN_QUERY ? `code-search:${toQueryString({ ...debounced, q: query })}` : null;
  const swr = useSWR<CodeSearchResponse>(
    key,
    () =>
      codeSearch(query, {
        mode: debounced.mode,
        regex: debounced.regex,
        case_sensitive: debounced.caseSensitive,
        whole_word: debounced.wholeWord,
        path_glob: debounced.glob,
        repos: debounced.repos,
      }),
    { revalidateOnFocus: false, keepPreviousData: true },
  );
  return { key, ...swr };
}

function SearchForm({
  state,
  update,
  repos,
}: {
  state: SearchState;
  update: (patch: Partial<SearchState>) => void;
  repos: SearchableRepo[];
}) {
  const t = useTranslations("codeSearch");
  const toggleRepo = (id: string) =>
    update({
      repos: state.repos.includes(id) ? state.repos.filter((r) => r !== id) : [...state.repos, id],
    });

  return (
    <form role="search" onSubmit={(e) => e.preventDefault()} className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-0 flex-1 basis-full sm:basis-auto">
          <Search
            className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[var(--color-text-tertiary)]"
            aria-hidden
          />
          <Input
            autoFocus
            type="search"
            value={state.q}
            onChange={(e) => update({ q: e.target.value })}
            placeholder={state.mode === "path" ? t("placeholderPath") : t("placeholderContent")}
            aria-label={t("queryLabel")}
            className="h-11 pl-9 font-mono text-base sm:h-9 sm:text-sm"
            spellCheck={false}
            autoCapitalize="off"
            autoCorrect="off"
          />
        </div>
        <div className="flex items-center gap-1.5">
          <OptionToggle
            active={state.caseSensitive}
            onClick={() => update({ caseSensitive: !state.caseSensitive })}
            label={t("caseSensitive")}
          >
            <CaseSensitive className="h-4 w-4" />
          </OptionToggle>
          <OptionToggle
            active={state.wholeWord}
            onClick={() => update({ wholeWord: !state.wholeWord })}
            label={t("wholeWord")}
          >
            <WholeWord className="h-4 w-4" />
          </OptionToggle>
          <OptionToggle
            active={state.regex}
            onClick={() => update({ regex: !state.regex })}
            label={t("regex")}
          >
            <Regex className="h-4 w-4" />
          </OptionToggle>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <Segmented<Mode>
          label={t("modeLabel")}
          value={state.mode}
          onChange={(mode) => update({ mode })}
          options={[
            { value: "content", label: t("modeContent") },
            { value: "path", label: t("modePath") },
          ]}
        />
        <Input
          value={state.glob}
          onChange={(e) => update({ glob: e.target.value })}
          placeholder={t("globPlaceholder")}
          aria-label={t("globLabel")}
          className="h-11 w-full font-mono text-base sm:h-9 sm:w-56 sm:text-sm"
          spellCheck={false}
          autoCapitalize="off"
          autoCorrect="off"
        />
      </div>

      {repos.length > 1 && (
        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label={t("reposLabel")}>
          <RepoChip active={state.repos.length === 0} onClick={() => update({ repos: [] })}>
            {t("allRepos")}
          </RepoChip>
          {repos.map((r) => (
            <RepoChip key={r.id} active={state.repos.includes(r.id)} onClick={() => toggleRepo(r.id)}>
              {r.name}
            </RepoChip>
          ))}
        </div>
      )}
    </form>
  );
}

function ResultsSummary({ data, repoCount, loading }: { data: CodeSearchResponse; repoCount: number; loading: boolean }) {
  const t = useTranslations("codeSearch");
  const common = { files: formatNumber(data.total_files), repos: repoCount, ms: formatNumber(data.elapsed_ms) };
  const failed = data.repos.filter((r) => r.error);
  const noticed = data.repos.filter((r) => r.notice && !r.error);
  return (
    <>
      <p className="text-sm text-[var(--color-text-secondary)]">
        {data.mode === "path"
          ? t("summaryPath", common)
          : t("summaryContent", { ...common, matches: formatNumber(data.total_matches) })}
        {data.truncated && <> · {t("truncated")}</>}
        {loading && <> · {t("searching")}</>}
      </p>
      {failed.length > 0 && (
        <p className="text-xs text-[var(--color-text-tertiary)]">
          {t("repoErrors", { repos: failed.map((r) => r.repo_name).join(", ") })}
        </p>
      )}
      {noticed.map((r) => (
        <p key={r.repo_id} className="text-xs text-[var(--color-text-tertiary)]">
          {t("repoNotice", { repo: r.repo_name, notice: r.notice ?? "" })}
        </p>
      ))}
    </>
  );
}

function SearchResults({ data, loading }: { data: CodeSearchResponse; loading: boolean }) {
  const t = useTranslations("codeSearch");
  const groups = useMemo(() => groupByRepo(data.results), [data]);
  return (
    <>
      <ResultsSummary data={data} repoCount={groups.length} loading={loading} />
      {groups.length === 0 ? (
        <EmptyState tone="filtered" title={t("noResults")} />
      ) : (
        groups.map((g) => (
          <Fragment key={g.repoId}>
            <h2 className="flex items-baseline gap-2 pt-2 text-sm font-semibold text-[var(--color-text-primary)]">
              <Link href={`/repos/${g.repoId}/overview`} className="hover:underline">
                {g.repoName}
              </Link>
              <span className="text-xs font-normal text-[var(--color-text-tertiary)]">
                {t("filesCount", { count: g.hits.length })}
              </span>
            </h2>
            <ul className="space-y-2">
              {g.hits.map((hit) => (
                <ResultFile key={`${hit.repo_id}:${hit.file_path}`} hit={hit} />
              ))}
            </ul>
          </Fragment>
        ))
      )}
    </>
  );
}

export function CodeSearchView({ repos }: { repos: SearchableRepo[] }) {
  const t = useTranslations("codeSearch");
  const { state, debounced, update } = useUrlSearchState();
  const { key, data, error, isLoading } = useCodeSearchResults(debounced);
  const errorMessage =
    error instanceof ApiClientError ? error.message : error ? t("errorGeneric") : null;

  let body: React.ReactNode = null;
  if (!key) {
    body = (
      <EmptyState icon={<Search />} title={t("emptyTitle")} description={t("emptyDescription", { count: repos.length })} />
    );
  } else if (errorMessage) {
    body = (
      <div className="flex items-start gap-2 rounded-md border border-[var(--color-border-default)] p-3 text-sm text-[var(--color-text-secondary)]">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-[var(--color-warning)]" aria-hidden />
        <span>{errorMessage}</span>
      </div>
    );
  } else if (data) {
    body = <SearchResults data={data} loading={isLoading} />;
  } else if (isLoading) {
    body = <p className="text-sm text-[var(--color-text-tertiary)]">{t("searching")}</p>;
  }

  return (
    <div className="space-y-5">
      <SearchForm state={state} update={update} repos={repos} />
      <section aria-live="polite" className="space-y-4">
        {body}
      </section>
    </div>
  );
}

function RepoChip({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={cn(
        "inline-flex min-h-11 items-center rounded-full border px-3 text-xs transition-colors sm:min-h-7",
        "focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-[var(--color-focus-ring)]",
        active
          ? "border-[var(--color-accent-primary)] bg-[var(--color-accent-primary)]/15 text-[var(--color-text-primary)]"
          : "border-[var(--color-border-default)] text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)]",
      )}
    >
      {children}
    </button>
  );
}
