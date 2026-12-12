"use client";

import { useRef, useState, type ChangeEvent, type KeyboardEvent } from "react";
import { Save, X } from "lucide-react";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { DEFAULT_WIKI_STYLE, WIKI_STYLES } from "@repowise-dev/types";
import type { RepoSettingsValue, WikiStyle } from "@repowise-dev/types/settings";
import { CopyLine, SettingsRow, SettingsRows, useSaveState } from "./settings-primitives";
import type { CopyLineLabels, SaveIndicatorLabels } from "./settings-primitives";

/** The General form's copy; a host passes translations over these. */
export interface GeneralFormLabels {
  repositoryName: string;
  defaultBranch: string;
  defaultBranchHint: string;
  localPath: string;
  localPathHint: string;
  remoteUrl: string;
  excludedPaths: string;
  excludedPathsHint: string;
  docStyle: string;
  docStyleHint: string;
  nothingSkipped: string;
  newPatternAria: string;
  patternPlaceholder: string;
  add: string;
  common: string;
  /** `Remove {pattern}`'s accessible name. */
  removeTemplate: string;
  /** `Add {pattern}`'s accessible name. */
  addTemplate: string;
  styleAria: string;
  /** Placeholder for the branch field. */
  branchPlaceholder: string;
  /** What the copy button copies, for its accessible name. */
  localPathWhat: string;
  remoteUrlWhat: string;
  saveChanges: string;
  saving: string;
  saveIndicator: SaveIndicatorLabels;
  copy: CopyLineLabels;
}

export const DEFAULT_GENERAL_FORM_LABELS: GeneralFormLabels = {
  repositoryName: "Repository name",
  defaultBranch: "Default branch",
  defaultBranchHint: "The branch that gets indexed.",
  localPath: "Local path",
  localPathHint: "Fixed once the repository is registered.",
  remoteUrl: "Remote URL",
  excludedPaths: "Excluded paths",
  excludedPathsHint:
    "Gitignore-style patterns, relative to the repo root, that indexing and generation skip. .gitignore and .repowiseIgnore always apply.",
  docStyle: "Documentation style",
  docStyleHint:
    "The voice and density of generated pages. Changing it offers to regenerate the docs.",
  nothingSkipped:
    "Nothing extra is skipped yet. Add a pattern to keep vendored, built or generated files out of the index and the docs.",
  newPatternAria: "New excluded pattern",
  patternPlaceholder: "e.g. vendor/, src/generated/**",
  add: "Add",
  common: "Common:",
  removeTemplate: "Remove {pattern}",
  addTemplate: "Add {pattern}",
  styleAria: "Documentation style",
  branchPlaceholder: "main",
  localPathWhat: "local path",
  remoteUrlWhat: "remote URL",
  saveChanges: "Save changes",
  saving: "Saving…",
  saveIndicator: {
    saving: "Saving…",
    saved: "Saved",
    couldNotSave: "Could not save",
  },
  copy: {
    copied: "Copied",
    copyTemplate: "Copy {what}",
    value: "value",
  },
};

const SUGGESTIONS = [
  "vendor/",
  "dist/",
  "build/",
  "node_modules/",
  "*.generated.*",
  "**/fixtures/**",
];

type Field = keyof RepoSettingsValue;
type TextField = "name" | "default_branch";

function arraysEqual(a: string[], b: string[]) {
  return a.length === b.length && a.every((v, i) => v === b[i]);
}

function withStyle(value: RepoSettingsValue): RepoSettingsValue {
  return { ...value, wiki_style: value.wiki_style ?? DEFAULT_WIKI_STYLE };
}

export interface GeneralFormProps {
  /** Initial form value. Also used as the "saved" baseline for dirty-check. */
  value: RepoSettingsValue;
  /**
   * Optional save handler. When omitted, the form renders read-only — useful
   * for hosted, where multi-tenant settings persistence is deferred to the
   * Phase 5 RBAC data-model rewrite. Rejecting rolls an autosaved field back.
   */
  onSubmit?: (next: RepoSettingsValue) => Promise<void>;
  /**
   * Save each field as it is committed (blur or Enter for text, on click for
   * the rest) with a "Saved" tick on its row, instead of one Save button.
   */
  autosave?: boolean;
  /** Read-only fields shown alongside the editable form. */
  localPath?: string;
  remoteUrl?: string;
  /**
   * Copy displayed underneath the disabled save button when `onSubmit` is
   * absent. Defaults to a generic "managed elsewhere" line.
   */
  disabledHint?: string;
  /** Translations for the form's copy; defaults to English. */
  labels?: Partial<GeneralFormLabels>;
}

/** The form's values, the last saved baseline, and both save models. */
function useGeneralFormState(value: RepoSettingsValue, onSubmit: GeneralFormProps["onSubmit"]) {
  const [form, setForm] = useState<RepoSettingsValue>(() => withStyle(value));
  const [saving, setSaving] = useState(false);
  const [field, setField] = useState<Field | null>(null);
  const save = useSaveState();
  // Writes are whole-object, so each builds on the newest intended value;
  // a failure puts its field back to what the server last accepted.
  const saved = useRef<RepoSettingsValue>(withStyle(value));
  const pending = useRef<RepoSettingsValue>(withStyle(value));
  // Which write the baseline came from, so a slower older success never
  // replaces a newer one, and a superseded success still counts as saved.
  const writeSeq = useRef(0);
  const savedSeq = useRef(0);

  const set = <K extends Field>(key: K, next: RepoSettingsValue[K]) =>
    setForm((f) => ({ ...f, [key]: next }));

  async function commit<K extends Field>(key: K, next: RepoSettingsValue[K]) {
    if (!onSubmit) return;
    const nextValue = { ...pending.current, [key]: next };
    pending.current = nextValue;
    set(key, next);
    setField(key);
    const mine = ++writeSeq.current;
    const outcome = await save.track(async () => {
      await onSubmit(nextValue);
      if (mine > savedSeq.current) {
        saved.current = nextValue;
        savedSeq.current = mine;
      }
    });
    // Only the field that failed goes back; an older write still in flight
    // for another field keeps its value and rolls back itself if it fails.
    if (outcome === "failed") {
      const accepted = saved.current[key];
      pending.current = { ...pending.current, [key]: accepted };
      set(key, accepted);
    }
  }

  async function submitAll() {
    if (!onSubmit) return;
    setSaving(true);
    try {
      await onSubmit(form);
      saved.current = form;
      pending.current = form;
    } finally {
      setSaving(false);
    }
  }

  const hasChanges =
    form.name !== saved.current.name ||
    form.default_branch !== saved.current.default_branch ||
    !arraysEqual(form.exclude_patterns, saved.current.exclude_patterns) ||
    form.wiki_style !== saved.current.wiki_style;

  const rowSave = (key: Field) =>
    field === key ? { saveState: save.state, saveError: save.error } : {};

  return { form, set, commit, submitAll, saving, hasChanges, saved, pending, rowSave };
}

export function GeneralForm({
  value,
  onSubmit,
  autosave = false,
  localPath,
  remoteUrl,
  disabledHint = "Editing repository settings is not yet available on this surface.",
  labels,
}: GeneralFormProps) {
  const l = {
    ...DEFAULT_GENERAL_FORM_LABELS,
    ...labels,
    saveIndicator: { ...DEFAULT_GENERAL_FORM_LABELS.saveIndicator, ...labels?.saveIndicator },
    copy: { ...DEFAULT_GENERAL_FORM_LABELS.copy, ...labels?.copy },
  };
  const state = useGeneralFormState(value, onSubmit);
  const { form, set, saved, pending, rowSave } = state;
  const readOnly = onSubmit === undefined;
  const live = autosave && !readOnly;

  /** Text fields: autosave commits on blur or Enter; an emptied field reverts. */
  function commitText(key: TextField) {
    if (!live) return;
    const next = form[key].trim();
    if (!next) set(key, saved.current[key]);
    else if (next !== pending.current[key]) void state.commit(key, next);
  }

  function setPatterns(next: string[]) {
    if (live) void state.commit("exclude_patterns", next);
    else set("exclude_patterns", next);
  }

  function setStyle(next: WikiStyle) {
    if (next === form.wiki_style) return;
    if (live) void state.commit("wiki_style", next);
    else set("wiki_style", next);
  }

  const textProps = (key: TextField) => ({
    value: form[key],
    onChange: (e: ChangeEvent<HTMLInputElement>) => set(key, e.target.value),
    onBlur: () => commitText(key),
    onKeyDown: (e: KeyboardEvent<HTMLInputElement>) => {
      if (e.key === "Enter") commitText(key);
    },
    className: "max-w-sm",
    disabled: readOnly,
  });

  return (
    <div className="space-y-4">
      <SettingsRows>
        <SettingsRow label={l.repositoryName} htmlFor="repo-name" {...rowSave("name")} saveLabels={l.saveIndicator}>
          <Input id="repo-name" placeholder="my-project" {...textProps("name")} />
        </SettingsRow>
        <SettingsRow
          label={l.defaultBranch}
          htmlFor="repo-branch"
          hint={l.defaultBranchHint}
          saveLabels={l.saveIndicator}
          {...rowSave("default_branch")}
        >
          <Input id="repo-branch" placeholder={l.branchPlaceholder} {...textProps("default_branch")} />
        </SettingsRow>
        {localPath && (
          <SettingsRow label={l.localPath} hint={l.localPathHint}>
            <CopyLine plain value={localPath} copyLabel={l.localPathWhat} labels={l.copy} />
          </SettingsRow>
        )}
        {remoteUrl && (
          <SettingsRow label={l.remoteUrl}>
            <CopyLine plain value={remoteUrl} copyLabel={l.remoteUrlWhat} labels={l.copy} />
          </SettingsRow>
        )}
        <SettingsRow
          label={l.excludedPaths}
          htmlFor="exclude-pattern"
          hint={l.excludedPathsHint}
          saveLabels={l.saveIndicator}
          {...rowSave("exclude_patterns")}
        >
          <ExcludedPaths patterns={form.exclude_patterns} readOnly={readOnly} onChange={setPatterns} labels={l} />
        </SettingsRow>
        <SettingsRow
          label={l.docStyle}
          hint={l.docStyleHint}
          saveLabels={l.saveIndicator}
          {...rowSave("wiki_style")}
        >
          <StylePicker value={form.wiki_style ?? DEFAULT_WIKI_STYLE} readOnly={readOnly} onChange={setStyle} styleAria={l.styleAria} />
        </SettingsRow>
      </SettingsRows>

      {!live && (
        <div className="space-y-1.5">
          <Button
            onClick={() => void state.submitAll()}
            disabled={readOnly || !state.hasChanges || state.saving}
            size="sm"
            className="gap-2"
          >
            <Save className="h-3.5 w-3.5" />
            {state.saving ? l.saving : l.saveChanges}
          </Button>
          {readOnly && <p className="text-xs text-[var(--color-text-tertiary)]">{disabledHint}</p>}
        </div>
      )}
    </div>
  );
}

function ExcludedPaths({
  patterns,
  readOnly,
  onChange,
  labels,
}: {
  patterns: string[];
  readOnly: boolean;
  onChange: (next: string[]) => void;
  labels: GeneralFormLabels;
}) {
  const [draft, setDraft] = useState("");
  const l = labels;

  function add(pattern: string) {
    const trimmed = pattern.trim();
    if (!trimmed || patterns.includes(trimmed)) return;
    onChange([...patterns, trimmed]);
    setDraft("");
  }

  return (
    <div className="space-y-3">
      {patterns.length === 0 ? (
        <p className="text-xs leading-relaxed text-[var(--color-text-tertiary)] [text-wrap:pretty]">
          {l.nothingSkipped}
        </p>
      ) : (
        <div className="flex flex-wrap gap-1.5">
          {patterns.map((p) => (
            <span
              key={p}
              className="inline-flex items-center gap-1 rounded-full border border-[var(--color-border-default)] bg-[var(--color-bg-inset)] px-2.5 py-0.5 font-mono text-xs text-[var(--color-text-primary)]"
            >
              {p}
              {!readOnly && (
                <button
                  type="button"
                  onClick={() => onChange(patterns.filter((x) => x !== p))}
                  className="text-[var(--color-text-tertiary)] transition-colors hover:text-[var(--color-text-primary)]"
                  aria-label={l.removeTemplate.replace("{pattern}", p)}
                >
                  <X className="h-3 w-3" />
                </button>
              )}
            </span>
          ))}
        </div>
      )}

      {!readOnly && (
        <>
          <div className="flex max-w-sm gap-2">
            <Input
              id="exclude-pattern"
              aria-label={l.newPatternAria}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  add(draft);
                }
              }}
              placeholder={l.patternPlaceholder}
              className="font-mono text-xs"
            />
            <Button type="button" variant="outline" size="sm" onClick={() => add(draft)} disabled={!draft.trim()}>
              {l.add}
            </Button>
          </div>
          <Suggestions patterns={patterns} onAdd={add} labels={l} />
        </>
      )}
    </div>
  );
}

/** Common patterns as quiet text buttons; one already added is left out. */
function Suggestions({
  patterns,
  onAdd,
  labels,
}: {
  patterns: string[];
  onAdd: (pattern: string) => void;
  labels: GeneralFormLabels;
}) {
  const l = labels;
  const left = SUGGESTIONS.filter((s) => !patterns.includes(s));
  if (left.length === 0) return null;
  return (
    <p className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-[var(--color-text-tertiary)]">
      <span>{l.common}</span>
      {left.map((suggestion) => (
        <button
          key={suggestion}
          type="button"
          onClick={() => onAdd(suggestion)}
          aria-label={l.addTemplate.replace("{pattern}", suggestion)}
          className="rounded-sm font-mono text-[var(--color-text-secondary)] underline decoration-[var(--color-border-hover)] underline-offset-[3px] transition-colors hover:text-[var(--color-text-primary)] hover:decoration-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
        >
          {suggestion}
        </button>
      ))}
    </p>
  );
}

/** The styles as a radio list in hairline rows; a card per option inside a
 *  settings row was a box inside a box. Each option is a button with the
 *  radio role, not a native radio: a native group changes (and so autosaves)
 *  on every arrow key, writing each style passed on the way. */
function StylePicker({
  value,
  readOnly,
  onChange,
  styleAria,
}: {
  value: WikiStyle;
  readOnly: boolean;
  onChange: (next: WikiStyle) => void;
  styleAria: string;
}) {
  return (
    <div role="radiogroup" aria-label={styleAria} className="flex flex-col">
      {WIKI_STYLES.map((style) => {
        const selected = value === style.id;
        return (
          <button
            key={style.id}
            type="button"
            role="radio"
            aria-checked={selected}
            disabled={readOnly}
            onClick={() => onChange(style.id)}
            className="flex items-start gap-3 border-b border-[var(--color-border-default)] py-2.5 text-left first:pt-0 last:border-b-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] disabled:cursor-not-allowed disabled:opacity-60"
          >
            <span
              aria-hidden
              className={`mt-1 flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full border ${
                selected ? "border-[var(--color-accent-primary)]" : "border-[var(--color-border-hover)]"
              }`}
            >
              {selected && <span className="h-1.5 w-1.5 rounded-full bg-[var(--color-accent-primary)]" />}
            </span>
            <span className="min-w-0">
              <span className="block text-sm font-medium text-[var(--color-text-primary)]">{style.label}</span>
              <span className="block text-xs text-[var(--color-text-secondary)]">{style.description}</span>
            </span>
          </button>
        );
      })}
    </div>
  );
}
