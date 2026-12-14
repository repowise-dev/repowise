"use client";

import { useRef, useState, type ChangeEvent, type KeyboardEvent } from "react";
import { Save, X } from "lucide-react";
import { useSettingsCopy } from "./settings-copy";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { DEFAULT_WIKI_STYLE, WIKI_STYLES } from "@repowise-dev/types";
import type { RepoSettingsValue, WikiStyle } from "@repowise-dev/types/settings";
import { CopyLine, SettingsRow, SettingsRows, useSaveState } from "./settings-primitives";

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
  disabledHint,
}: GeneralFormProps) {
  const copy = useSettingsCopy();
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
        <SettingsRow label={copy("general.name", "Repository name")} htmlFor="repo-name" {...rowSave("name")}>
          <Input id="repo-name" placeholder="my-project" {...textProps("name")} />
        </SettingsRow>
        <SettingsRow
          label={copy("general.branch", "Default branch")}
          htmlFor="repo-branch"
          hint={copy("general.branchHint", "The branch that gets indexed.")}
          {...rowSave("default_branch")}
        >
          <Input id="repo-branch" placeholder="main" {...textProps("default_branch")} />
        </SettingsRow>
        {localPath && (
          <SettingsRow label={copy("general.path", "Local path")} hint={copy("general.pathHint", "Fixed once the repository is registered.")}>
            <CopyLine plain value={localPath} copyLabel={copy("general.path", "local path")} />
          </SettingsRow>
        )}
        {remoteUrl && (
          <SettingsRow label={copy("general.remote", "Remote URL")}>
            <CopyLine plain value={remoteUrl} copyLabel={copy("general.remote", "remote URL")} />
          </SettingsRow>
        )}
        <SettingsRow
          label={copy("general.exclude", "Excluded paths")}
          htmlFor="exclude-pattern"
          hint={copy("general.excludeHint", "Gitignore-style patterns, relative to the repo root, that indexing and generation skip. .gitignore and .repowiseIgnore always apply.")}
          {...rowSave("exclude_patterns")}
        >
          <ExcludedPaths patterns={form.exclude_patterns} readOnly={readOnly} onChange={setPatterns} />
        </SettingsRow>
        <SettingsRow
          label={copy("general.style", "Documentation style")}
          hint={copy("general.styleHint", "The voice and density of generated pages. Changing it offers to regenerate the docs.")}
          {...rowSave("wiki_style")}
        >
          <StylePicker value={form.wiki_style ?? DEFAULT_WIKI_STYLE} readOnly={readOnly} onChange={setStyle} />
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
            {state.saving ? copy("general.saving", "Saving…") : copy("general.save", "Save changes")}
          </Button>
          {readOnly && <p className="text-xs text-[var(--color-text-tertiary)]">{disabledHint ?? copy("general.disabled", "Editing repository settings is not yet available on this surface.")}</p>}
        </div>
      )}
    </div>
  );
}

function ExcludedPaths({
  patterns,
  readOnly,
  onChange,
}: {
  patterns: string[];
  readOnly: boolean;
  onChange: (next: string[]) => void;
}) {
  const copy = useSettingsCopy();
  const [draft, setDraft] = useState("");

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
          {copy("general.empty", "Nothing extra is skipped yet. Add a pattern to keep vendored, built or generated files out of the index and the docs.")}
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
                  aria-label={copy("general.remove", `Remove ${p}`, { pattern: p })}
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
              aria-label={copy("general.newPattern", "New excluded pattern")}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  add(draft);
                }
              }}
              placeholder={copy("general.example", "e.g. vendor/, src/generated/**")}
              className="font-mono text-xs"
            />
            <Button type="button" variant="outline" size="sm" onClick={() => add(draft)} disabled={!draft.trim()}>
              {copy("general.add", "Add")}
            </Button>
          </div>
          <Suggestions patterns={patterns} onAdd={add} />
        </>
      )}
    </div>
  );
}

/** Common patterns as quiet text buttons; one already added is left out. */
function Suggestions({ patterns, onAdd }: { patterns: string[]; onAdd: (pattern: string) => void }) {
  const copy = useSettingsCopy();
  const left = SUGGESTIONS.filter((s) => !patterns.includes(s));
  if (left.length === 0) return null;
  return (
    <p className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-[var(--color-text-tertiary)]">
      <span>{copy("general.common", "Common:")}</span>
      {left.map((suggestion) => (
        <button
          key={suggestion}
          type="button"
          onClick={() => onAdd(suggestion)}
          aria-label={copy("general.addPattern", `Add ${suggestion}`, { pattern: suggestion })}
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
}: {
  value: WikiStyle;
  readOnly: boolean;
  onChange: (next: WikiStyle) => void;
}) {
  const copy = useSettingsCopy();
  return (
    <div role="radiogroup" aria-label={copy("general.style", "Documentation style")} className="flex flex-col">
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
              <span className="block text-sm font-medium text-[var(--color-text-primary)]">{copy(`styles.${style.id}.label`, style.label)}</span>
              <span className="block text-xs text-[var(--color-text-secondary)]">{copy(`styles.${style.id}.description`, style.description)}</span>
            </span>
          </button>
        );
      })}
    </div>
  );
}
