"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowLeft,
  CheckCircle2,
  FileText,
  Info,
  Settings,
  XCircle,
} from "lucide-react";
import { Spinner } from "../ui/spinner";
import { Button } from "../ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogFooter,
} from "../ui/dialog";
import { Label } from "../ui/label";
import { Input } from "../ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "../ui/select";
import { formatNumber } from "../lib/format";

/** Built-in wiki styles (mirrors the server's style registry). */
export const WIKI_STYLE_OPTIONS = [
  {
    name: "comprehensive",
    label: "Comprehensive",
    description: "Full, narrative documentation for humans and AI (default).",
  },
  {
    name: "caveman",
    label: "Caveman",
    description: "Token-condensed, AI-first pages. Terse fragments, ~70% smaller.",
  },
  {
    name: "reference",
    label: "Reference",
    description: "API-manual style. Signature-dense, exhaustive, minimal narrative.",
  },
  {
    name: "tutorial",
    label: "Tutorial",
    description: "Guided, beginner-friendly walkthroughs that teach the codebase.",
  },
] as const;

export const DEFAULT_WIKI_STYLE = "comprehensive";

/** Estimates above this auto-start quietly; above it, an explicit confirm is
 * required (same threshold as the CLI's pre-generation cost gate). */
export const COST_GATE_USD = 2.0;

export interface AddRepoPreflightResult {
  provider: {
    ok: boolean;
    /** False only when no provider is chosen; absent on an older server. */
    configured?: boolean;
    name: string | null;
    model: string | null;
    error: string | null;
  };
  file_count: number;
  estimate: {
    total_pages: number;
    estimated_cost_usd: number;
    cost_low_usd: number | null;
    cost_high_usd: number | null;
    is_calibrated: boolean;
  } | null;
}

export interface AddRepoInput {
  name: string;
  local_path: string;
  url?: string | undefined;
  default_branch?: string | undefined;
  wiki_style?: string | undefined;
}

export interface ProviderStatus {
  provider: string | null;
  model: string | null;
  signedIn?: string[];
}

export interface AddRepoWizardAdapter {
  /** Register the repo without indexing; resolves to its id. Rejects with a
   * message (e.g. "path is not a git repository") that is shown inline. */
  createRepo: (input: AddRepoInput) => Promise<{ id: string; name: string }>;
  /** Provider smoke test + size/cost estimate for the registered repo. */
  preflight: (repoId: string) => Promise<AddRepoPreflightResult>;
  /** Kick off the first full index; resolves to the job id. */
  startIndex: (repoId: string) => Promise<{ job_id: string }>;
  /** Currently active provider/model, or null when none is configured.
   * Shown as a readiness hint before the repo is even registered. With no
   * provider, `signedIn` names the agent CLIs signed in on this machine
   * (Claude Code, Codex, OpenCode): offered for the docs, never picked. */
  getProviderStatus?: () => Promise<ProviderStatus | null>;
  /** Where the provider/API-key settings live, for recovery links. */
  settingsHref?: string;
  /** Called when indexing started (jobId set) or the user chose to finish
   * without starting one (jobId null). Navigate to the repo from here. */
  onDone: (repoId: string, jobId: string | null) => void;
}

type Step = "details" | "checking" | "confirm" | "provider-error";

function formatCostRange(est: NonNullable<AddRepoPreflightResult["estimate"]>): string {
  if (est.cost_low_usd != null && est.cost_high_usd != null) {
    return `$${est.cost_low_usd.toFixed(2)} - $${est.cost_high_usd.toFixed(2)}`;
  }
  return `$${est.estimated_cost_usd.toFixed(2)}`;
}

/** The offer for signed-in agent CLIs, or null when none is signed in. */
function signedInLine(names: string[] | undefined, l: AddRepoWizardLabels): string | null {
  if (!names?.length) return null;
  const many = names.length > 1;
  const template = many ? l.signedInMany : l.signedInOne;
  return template.replace("{providers}", names.join(", "));
}

/** The details step's copy; a host passes translations over these. */
export interface AddRepoWizardLabels {
  title: string;
  /** What happens after Continue, under the title. */
  lede: string;
  name: string;
  localPath: string;
  localPathHint: string;
  remoteUrl: string;
  optional: string;
  branch: string;
  docStyle: string;
  cancel: string;
  submit: string;
  submitting: string;
  /** Placeholder for the local path field. */
  localPathPlaceholder: string;
  /** Placeholder for the branch field. */
  branchPlaceholder: string;
  /** `Docs will use {provider}`, shown when a provider is configured. */
  docsWillUse: string;
  /** The paragraph shown when no model is set up. */
  noModelIndex: string;
  /** What the fallback line says after the signed-in list, or on its own. */
  addModelLater: string;
  /** `{provider} are signed in here: choose one under Models to have it write the docs. ` */
  signedInMany: string;
  /** `{provider} is signed in here: choose it under Models to have it write the docs. ` */
  signedInOne: string;
  /** The link to the model settings. */
  models: string;
  checkingTitle: string;
  checkingBody: string;
  providerErrorTitle: string;
  /** `{provider} check failed`. */
  providerCheckFailed: string;
  providerNotLoaded: string;
  providerErrorBody: string;
  backAria: string;
  back: string;
  finishWithoutIndexing: string;
  providerSettings: string;
  retryCheck: string;
  readyTitle: string;
  files: string;
  docPages: string;
  /** `Estimated generation cost: {cost}`. */
  estimatedCost: string;
  /** Suffix on the estimate's provider line. */
  calibrated: string;
  roughEstimate: string;
  notNow: string;
  starting: string;
  startIndexing: string;
  /** `Start indexing (~{cost})`. */
  startIndexingCost: string;
}

export const DEFAULT_ADD_REPO_WIZARD_LABELS: AddRepoWizardLabels = {
  title: "Add repository",
  lede:
    "Indexing runs on this machine and needs no API key. Then connect your agent, so it answers from the map instead of reading file after file.",
  name: "Name",
  localPath: "Local path",
  localPathHint: "Absolute path to a local git checkout.",
  remoteUrl: "Remote URL",
  optional: "(optional)",
  branch: "Default branch",
  docStyle: "Documentation style",
  cancel: "Cancel",
  submit: "Continue",
  submitting: "Adding…",
  localPathPlaceholder: "C:\\Users\\you\\projects\\my-project",
  branchPlaceholder: "main",
  docsWillUse: "Docs will use {provider}",
  noModelIndex:
    "No model set up, so Repowise indexes the code, health and decisions now and builds the docs from the code. ",
  addModelLater: "Add a model later to write the how and why. ",
  signedInMany: "{providers} are signed in here: choose one under Models to have it write the docs. ",
  signedInOne: "{providers} is signed in here: choose it under Models to have it write the docs. ",
  models: "Models",
  checkingTitle: "Getting ready to index",
  checkingBody: "Checking the provider and sizing the repository…",
  providerErrorTitle: "Model provider isn't ready",
  providerCheckFailed: "{provider} check failed",
  providerNotLoaded: "The configured model provider could not be loaded",
  providerErrorBody:
    "The repository is registered. Fix the provider (usually its API key) and retry the check, or finish now and index it later from its overview.",
  backAria: "Back to details",
  back: "Back",
  finishWithoutIndexing: "Finish without indexing",
  providerSettings: "Provider settings",
  retryCheck: "Retry check",
  readyTitle: "Ready to index",
  files: "files",
  docPages: "doc pages",
  estimatedCost: "Estimated generation cost: {cost}",
  calibrated: " · calibrated from previous runs",
  roughEstimate: " · rough estimate, actuals vary",
  notNow: "Not now",
  starting: "Starting…",
  startIndexing: "Start indexing",
  startIndexingCost: "Start indexing (~{cost})",
};

export interface AddRepoWizardProps {
  adapter: AddRepoWizardAdapter;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  labels?: Partial<AddRepoWizardLabels> | undefined;
}

/**
 * Add-repository flow: details (path, style) → preflight (provider smoke
 * test + cost estimate) → auto-start indexing. Cheap runs and runs with no
 * model start quietly; estimates above {@link COST_GATE_USD} stop for an
 * explicit confirm, and a configured provider that fails its check surfaces
 * its error with recovery paths before any spend.
 */
export function AddRepoWizard({ adapter, open, onOpenChange, labels: overrides }: AddRepoWizardProps) {
  const l = { ...DEFAULT_ADD_REPO_WIZARD_LABELS, ...overrides };
  const [step, setStep] = useState<Step>("details");
  const [name, setName] = useState("");
  const [localPath, setLocalPath] = useState("");
  const [url, setUrl] = useState("");
  const [branch, setBranch] = useState("main");
  const [wikiStyle, setWikiStyle] = useState<string>(DEFAULT_WIKI_STYLE);
  const [submitting, setSubmitting] = useState(false);
  const [pathError, setPathError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [repoId, setRepoId] = useState<string | null>(null);
  const [preflight, setPreflight] = useState<AddRepoPreflightResult | null>(null);
  const [providerHint, setProviderHint] = useState<ProviderStatus | null>(null);
  const [starting, setStarting] = useState(false);
  // Guards the preflight effect against firing twice (StrictMode) and
  // against a stale run resolving after the dialog moved on.
  const preflightRun = useRef(0);

  useEffect(() => {
    if (!open || !adapter.getProviderStatus) return;
    let cancelled = false;
    adapter.getProviderStatus().then(
      (s) => {
        if (!cancelled) setProviderHint(s);
      },
      () => {},
    );
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const reset = useCallback(() => {
    setStep("details");
    setName("");
    setLocalPath("");
    setUrl("");
    setBranch("main");
    setWikiStyle(DEFAULT_WIKI_STYLE);
    setPathError(null);
    setError(null);
    setRepoId(null);
    setPreflight(null);
    setStarting(false);
    preflightRun.current++;
  }, []);

  const handleOpenChange = (v: boolean) => {
    onOpenChange(v);
    if (!v) reset();
  };

  const startIndexing = useCallback(
    async (id: string) => {
      setStarting(true);
      setError(null);
      try {
        const { job_id } = await adapter.startIndex(id);
        handleOpenChange(false);
        adapter.onDone(id, job_id);
      } catch (e) {
        setError(e instanceof Error ? e.message : "Couldn't start indexing");
        setStep("confirm");
        setStarting(false);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [adapter],
  );

  const runPreflight = useCallback(
    async (id: string) => {
      const run = ++preflightRun.current;
      setStep("checking");
      setError(null);
      try {
        const result = await adapter.preflight(id);
        if (run !== preflightRun.current) return;
        setPreflight(result);
        // No model configured: index without one, as the CLI does. The
        // error step is for a configured provider that fails its check. A
        // server that omits `configured` cannot tell the two apart, so any
        // failed check stops on the error step there.
        if (!result.provider.ok && result.provider.configured !== false) {
          setStep("provider-error");
          return;
        }
        const cost = result.estimate?.estimated_cost_usd ?? 0;
        if (cost > COST_GATE_USD) {
          setStep("confirm");
          return;
        }
        // Below the gate: start quietly, same as the CLI.
        await startIndexing(id);
      } catch (e) {
        if (run !== preflightRun.current) return;
        setError(e instanceof Error ? e.message : "Preflight check failed");
        setStep("confirm");
      }
    },
    [adapter, startIndexing],
  );

  async function handleDetailsSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim() || !localPath.trim()) return;
    setSubmitting(true);
    setPathError(null);
    setError(null);
    try {
      const repo = await adapter.createRepo({
        name: name.trim(),
        local_path: localPath.trim(),
        url: url.trim() || undefined,
        default_branch: branch.trim() || "main",
        wiki_style: wikiStyle !== DEFAULT_WIKI_STYLE ? wikiStyle : undefined,
      });
      setRepoId(repo.id);
      await runPreflight(repo.id);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed to add repository";
      // Path problems are by far the most common failure; anchor them to the field.
      if (/path|director|git|exist/i.test(msg)) setPathError(msg);
      else setError(msg);
    } finally {
      setSubmitting(false);
    }
  }

  function handleFinishWithoutIndex() {
    if (!repoId) return;
    const id = repoId;
    handleOpenChange(false);
    adapter.onDone(id, null);
  }

  const estimate = preflight?.estimate ?? null;

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="sm:max-w-md w-[calc(100vw-2rem)] flex flex-col overflow-hidden">
        {step === "details" && (
          <>
            <DialogHeader>
              <DialogTitle>{l.title}</DialogTitle>
              <DialogDescription className="text-xs leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
                {l.lede}
              </DialogDescription>
            </DialogHeader>

            <form onSubmit={handleDetailsSubmit} className="space-y-4 py-2 min-w-0">
              <div className="space-y-1.5">
                <Label htmlFor="repo-name">{l.name}</Label>
                <Input
                  id="repo-name"
                  placeholder="my-project"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  required
                />
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="repo-path">{l.localPath}</Label>
                <Input
                  id="repo-path"
                  placeholder={l.localPathPlaceholder}
                  value={localPath}
                  onChange={(e) => {
                    setLocalPath(e.target.value);
                    setPathError(null);
                  }}
                  className="font-mono"
                  aria-invalid={!!pathError}
                  aria-describedby="repo-path-hint"
                  required
                />
                {pathError ? (
                  <p id="repo-path-hint" className="text-xs text-[var(--color-outdated)]">
                    {pathError}
                  </p>
                ) : (
                  <p id="repo-path-hint" className="text-xs text-[var(--color-text-tertiary)]">
                    {l.localPathHint}
                  </p>
                )}
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="space-y-1.5">
                  <Label htmlFor="repo-url">
                    {l.remoteUrl}{" "}
                    <span className="font-normal text-[var(--color-text-tertiary)]">
                      {l.optional}
                    </span>
                  </Label>
                  <Input
                    id="repo-url"
                    placeholder="https://github.com/org/repo"
                    value={url}
                    onChange={(e) => setUrl(e.target.value)}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="repo-branch">{l.branch}</Label>
                  <Input
                    id="repo-branch"
                    placeholder={l.branchPlaceholder}
                    value={branch}
                    onChange={(e) => setBranch(e.target.value)}
                  />
                </div>
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="repo-style">{l.docStyle}</Label>
                <Select value={wikiStyle} onValueChange={setWikiStyle}>
                  <SelectTrigger id="repo-style" aria-label={l.docStyle}>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {WIKI_STYLE_OPTIONS.map((s) => (
                      <SelectItem key={s.name} value={s.name} textValue={s.label}>
                        <span className="font-medium">{s.label}</span>
                        <span className="ml-1.5 text-xs text-[var(--color-text-tertiary)]">
                          {s.description}
                        </span>
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>

              {providerHint !== null &&
                (providerHint.provider ? (
                  <p className="flex items-center gap-1.5 text-xs text-[var(--color-text-tertiary)]">
                    <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-[var(--color-fresh)]" />
                    {l.docsWillUse.replace("{provider}", providerHint.provider)}
                    {providerHint.model ? ` · ${providerHint.model}` : ""}
                  </p>
                ) : (
                  <p className="flex items-start gap-1.5 text-xs text-[var(--color-text-tertiary)]">
                    <Info className="mt-px h-3.5 w-3.5 shrink-0" />
                    <span>
                      {l.noModelIndex}{" "}
                      {signedInLine(providerHint.signedIn, l) ?? l.addModelLater}
                      {adapter.settingsHref && (
                        <a
                          href={adapter.settingsHref}
                          className="text-[var(--color-accent-primary)] hover:underline"
                        >
                          {l.models}
                        </a>
                      )}
                    </span>
                  </p>
                ))}

              {error && <p className="text-sm text-[var(--color-outdated)]">{error}</p>}

              <DialogFooter>
                <Button type="button" variant="ghost" onClick={() => handleOpenChange(false)}>
                  {l.cancel}
                </Button>
                <Button
                  type="submit"
                  disabled={submitting || !name.trim() || !localPath.trim()}
                >
                  {submitting ? l.submitting : l.submit}
                </Button>
              </DialogFooter>
            </form>
          </>
        )}

        {step === "checking" && (
          <>
            <DialogHeader>
              <DialogTitle>{l.checkingTitle}</DialogTitle>
            </DialogHeader>
            <div className="flex flex-col items-center gap-3 py-8">
              <Spinner size="xl" className="text-[var(--color-accent-primary)]" />
              <p className="text-sm text-[var(--color-text-secondary)]">
                {l.checkingBody}
              </p>
            </div>
          </>
        )}

        {step === "provider-error" && preflight && (
          <>
            <DialogHeader>
              <DialogTitle>{l.providerErrorTitle}</DialogTitle>
            </DialogHeader>
            <div className="space-y-3 py-2">
              <div className="flex items-start gap-2 rounded-md border border-[var(--color-outdated)]/40 bg-[var(--color-outdated)]/10 px-3 py-2 text-sm">
                <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-[var(--color-outdated)]" />
                <div className="min-w-0">
                  <p className="font-medium text-[var(--color-text-primary)]">
                    {preflight.provider.name
                      ? l.providerCheckFailed.replace("{provider}", preflight.provider.name)
                      : l.providerNotLoaded}
                  </p>
                  {preflight.provider.error && (
                    <p className="mt-0.5 break-words text-xs text-[var(--color-text-secondary)]">
                      {preflight.provider.error}
                    </p>
                  )}
                </div>
              </div>
              <p className="text-xs text-[var(--color-text-tertiary)]">
                {l.providerErrorBody}
              </p>
            </div>
            <DialogFooter className="flex-wrap gap-2">
              <Button
                type="button"
                variant="ghost"
                onClick={() => setStep("details")}
                aria-label={l.backAria}
              >
                <ArrowLeft className="mr-1 h-3.5 w-3.5" />
                {l.back}
              </Button>
              <Button type="button" variant="ghost" onClick={handleFinishWithoutIndex}>
                {l.finishWithoutIndexing}
              </Button>
              {adapter.settingsHref && (
                <Button type="button" variant="outline" asChild>
                  <a href={adapter.settingsHref}>
                    <Settings className="mr-1.5 h-3.5 w-3.5" />
                    {l.providerSettings}
                  </a>
                </Button>
              )}
              <Button type="button" onClick={() => repoId && runPreflight(repoId)}>
                {l.retryCheck}
              </Button>
            </DialogFooter>
          </>
        )}

        {step === "confirm" && (
          <>
            <DialogHeader>
              <DialogTitle>{l.readyTitle}</DialogTitle>
            </DialogHeader>
            <div className="space-y-3 py-2">
              {preflight && (
                <div className="grid grid-cols-2 gap-2">
                  <div className="rounded border border-[var(--color-border-default)] p-2.5 text-center">
                    <p className="text-lg font-semibold text-[var(--color-text-primary)]">
                      {formatNumber(preflight.file_count)}
                    </p>
                    <p className="text-xs text-[var(--color-text-tertiary)]">{l.files}</p>
                  </div>
                  <div className="rounded border border-[var(--color-border-default)] p-2.5 text-center">
                    <p className="text-lg font-semibold text-[var(--color-text-primary)]">
                      {estimate ? formatNumber(estimate.total_pages) : "—"}
                    </p>
                    <p className="text-xs text-[var(--color-text-tertiary)]">{l.docPages}</p>
                  </div>
                </div>
              )}
              {estimate && (
                <div className="flex items-start gap-2 rounded-md border border-[var(--color-warning)]/40 bg-[var(--color-warning)]/10 px-3 py-2 text-sm">
                  <FileText className="mt-0.5 h-4 w-4 shrink-0 text-[var(--color-warning)]" />
                  <div>
                    <p className="font-medium text-[var(--color-text-primary)]">
                      {l.estimatedCost.replace("{cost}", formatCostRange(estimate))}
                    </p>
                    <p className="mt-0.5 text-xs text-[var(--color-text-secondary)]">
                      {preflight?.provider.name}
                      {preflight?.provider.model ? ` · ${preflight.provider.model}` : ""}
                      {estimate.is_calibrated ? l.calibrated : l.roughEstimate}
                    </p>
                  </div>
                </div>
              )}
              {error && <p className="text-sm text-[var(--color-outdated)]">{error}</p>}
            </div>
            <DialogFooter className="flex-wrap gap-2">
              <Button
                type="button"
                variant="ghost"
                onClick={() => setStep("details")}
                disabled={starting}
                aria-label={l.backAria}
              >
                <ArrowLeft className="mr-1 h-3.5 w-3.5" />
                {l.back}
              </Button>
              <Button
                type="button"
                variant="ghost"
                onClick={handleFinishWithoutIndex}
                disabled={starting}
              >
                {l.notNow}
              </Button>
              <Button
                type="button"
                onClick={() => repoId && startIndexing(repoId)}
                disabled={starting}
              >
                {starting
                  ? l.starting
                  : estimate
                    ? l.startIndexingCost.replace("{cost}", `$${estimate.estimated_cost_usd.toFixed(2)}`)
                    : l.startIndexing}
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
