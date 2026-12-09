import { bulletList, REPO_ROLE, type AiPromptFlavor } from "./shared";

// ─────────────────────────────────────────────────────────────────────
// Setup prompt: one Setup page row, handed to the agent to finish or fix
// ─────────────────────────────────────────────────────────────────────

export interface SetupPromptRow {
  /** The repository, as the dashboard names it. */
  repoName: string;
  /** The row's title, e.g. "Keep the index in sync". */
  title: string;
  /** What repowise detected, in a sentence or two. */
  state: string;
  /** The exact command that makes the change; omitted when no one command fixes it. */
  command?: string;
  /** How the agent checks the result. */
  verify: "status" | "doctor";
  /** Something is wrong: the agent says what the fix changes and waits for a yes. */
  fix?: boolean;
  /** Paths or names the state refers to, listed under it. */
  items?: string[];
  /** The finding is a `repowise doctor` check, so the prompt opens on it. */
  fromDoctor?: boolean;
}

const VERIFY: Record<SetupPromptRow["verify"], string> = {
  status: "repowise status",
  doctor: "repowise doctor",
};

const MAX_ITEMS = 20;

function itemLines(items: string[] | undefined): string | null {
  if (!items?.length) return null;
  const shown = items.slice(0, MAX_ITEMS).map((item) => `\`${item}\``);
  const more = items.length - shown.length;
  return bulletList([...shown, more > 0 ? `and ${more} more` : null]);
}

/** A sentence that ends in exactly one full stop. */
function sentence(text: string): string {
  const trimmed = text.trim().replace(/[.\s]+$/, "");
  return trimmed ? `${trimmed}.` : "";
}

/** What was found: a doctor check reads "title, detail"; a Setup row "title. state". */
function opening(row: SetupPromptRow): string {
  if (row.fromDoctor) {
    const detail = row.state.trim() ? `, ${row.state.trim()}` : "";
    return sentence(`\`repowise doctor\` in ${row.repoName} reports: ${row.title}${detail}`);
  }
  return `repowise reports for ${row.repoName}: ${sentence(row.title)} ${sentence(row.state)}`.trim();
}

/** What to do about it, worded for whether there is a fix and a command. */
function ask(row: SetupPromptRow): string {
  const check = `\`${VERIFY[row.verify]}\``;
  const again = row.fromDoctor && row.verify === "doctor" ? " again" : "";
  if (row.fix && row.command) {
    return `The fix is \`${row.command}\`. Tell me what it changes, run it once I agree, then run ${check}${again} to check.`;
  }
  if (row.fix) {
    return `No single command fixes this. Find the cause and tell me what you would change, make the change once I agree, then run ${check}${again} to check.`;
  }
  if (row.command) {
    return `Run \`${row.command}\` from the repository root, then run ${check} and tell me what it reports.`;
  }
  return `Run ${check} and tell me what it reports.`;
}

/**
 * A prompt for one Setup row: what repowise found in the repo, the command
 * that fixes it, and how to check. A fix asks the agent to say what the
 * command changes and to run it once the person agrees.
 */
export function buildSetupAiPrompt(
  row: SetupPromptRow,
  flavor: AiPromptFlavor = "generic",
): string {
  // Blocks joined by a blank line, so the prompt reads cleanly when pasted.
  return [REPO_ROLE[flavor], `${opening(row)} ${ask(row)}`, itemLines(row.items)]
    .filter(Boolean)
    .join("\n\n");
}

/**
 * The "Connect evidence" ask, word for word as core's
 * `agent_prompts/evidence.py` `CONNECT_EVIDENCE` (a parity test holds the
 * two equal). The commands come from `repowise evidence setup`, so none is
 * named here.
 */
export const CONNECT_EVIDENCE =
  "Connect runtime evidence to Repowise for this repository. From the repository root, run `repowise evidence setup --format json`. It prints, for each build unit, how to collect coverage and, where it can, profiles, and a `next_call`: the steps to run next, each with the directory (`cwd`) it runs in and any environment variables (`env`) it sets. Run those steps in order, exactly as printed, without changing their flags. If a step fails, read the error, fix the cause (a missing tool or dependency) and run the step again. When the steps are done, run `repowise evidence setup --format json` again and follow the new `next_call`. Stop when `next_call` is null or repeats what you already did. A step or runtime target with `<args>` in it (`next_call.optional` names the targets) is yours to finish: replace `<args>` with arguments that exercise real work, in the command and in its `ingest` line's workload (for a CLI `app`: `build --release`, and the workload `app build`), then run both. If the program cannot run here, run the steps of `next_call.fallback` instead, when it has one. A `next_call` whose `purpose` asks for what only I have (a token, an account's names) waits for me: ask me once, never make a value up, and skip it if I give none. Then tell me what `repowise evidence status` reports, and the `reason` setup gave or why you stopped.";

/** A prompt that has the agent collect coverage and profiles through `repowise evidence setup`. */
export function buildConnectEvidencePrompt(flavor: AiPromptFlavor = "generic"): string {
  return [REPO_ROLE[flavor], CONNECT_EVIDENCE].join("\n\n");
}

/**
 * The finish-setup pass, word for word as core's `agent_prompts/setup.py`
 * `FINISH_SETUP` (a parity test holds the two equal). The agent runs the
 * `repowise next` loop over the `improve_signal` actions. It names the
 * onboarding stages that lead (connect an agent, build the pages), a plugin
 * install (after the person's yes) and a secret (the person runs it).
 * `repowise next --prompt setup` prints the same text.
 */
export const FINISH_SETUP =
  "Finish setting up Repowise for this repository. From the repository root, run `repowise next --format json`. If its `onboarding` has the `stage` `connect_agent`, start there: no agent has called Repowise here yet. Run its `command` when it has one, which wires the coding agents installed here. If that does not wire the client you run in, add the server in `.repowise/mcp.json` to that client's MCP config. Then ask me to restart the agent so it loads the Repowise tools. With no `command` the agents are wired already and only that restart is left. If its `onboarding` has the `stage` `build_docs` and no model is set up here (no configured provider and no provider API key in the environment), run that `command` first. It then builds the pages from code and spends nothing. With a model set up it writes them with that model, a spend to ask me about. Then work through the actions whose tier is `improve_signal`, in the order printed. Each one has a `command`, or a `next_call` with the directory (`cwd`) it runs in. Run it as printed, keeping its flags. When an action's `commands` has a `cli` ending in `--format json` (the coverage and runtime evidence setup actions), run that `cli` instead. It prints a `next_call`: run its steps, then run that `cli` again, until `next_call` is null or repeats. A step with `<args>` in it is yours to finish: replace `<args>` with arguments of a representative run, in the command and in its ingest line's workload. If the program cannot run here, run the steps of `next_call.fallback` instead, when it has one. If a step fails, read the error, fix the cause (a missing tool or dependency) and run it again once. After each action, run `repowise next --format json` again and continue with what it prints. Stop when no `improve_signal` action is left, or when it repeats one you already ran.\nAn action with a `plugin` connects the running system, and its `commands` list every step it has left. `repowise plugins add <id>` installs the plugin once I agree, run with `--yes`. A `repowise config set-secret <VAR>` step is mine to run in my own terminal, so hand me the command and never ask for the token in chat. A placeholder such as `<value>` is filled in with what I give you, never run as printed.\nDo not spend money, install a plugin, or turn on anything that sends code to a model, without asking. If an action needs a model or would spend, installs a plugin, or a step asks for what only I have (a token, an account's names, a `<value>`), ask me one question, once, listing the options it prints (for example a signed-in Claude Code or a local Ollama), what the steps need and any `set-secret` command for me to run, and skip what I say no to or leave out. Never make up a token or a name. Ask me nothing else.\nWhen you are done, reply in at most six lines: what you turned on, what you skipped and why, anything I need to restart, and the one action from `repowise next` worth doing first.\nIf I decline before you start, run `repowise next --dismiss setup` so Repowise stops offering this.";

/** A prompt that has the agent finish setting up Repowise through `repowise next`. */
export function buildFinishSetupPrompt(flavor: AiPromptFlavor = "generic"): string {
  return [REPO_ROLE[flavor], FINISH_SETUP].join("\n\n");
}
