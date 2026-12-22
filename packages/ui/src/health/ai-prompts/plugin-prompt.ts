import { REPO_ROLE, type AiPromptFlavor } from "./shared";

/** A step only the person runs: it reads a secret from a hidden prompt. */
const PERSON_RUNS_PREFIX = "repowise config set-secret ";

/** One catalog entry, as `repowise plugins --format json` lists it under `available`. */
export interface PluginPromptRow {
  title: string;
  /** What connecting it gives, in one sentence. */
  unlocks: string;
  /** Why this repository is suggested it, e.g. "sentry-sdk in requirements.txt". */
  evidence?: string | null;
  /** The first step left: an install, a setting or a first sync. */
  command: string;
  /** The command that proves it worked, e.g. `repowise sources sync --source sentry`. */
  verify: string;
}

/** The steps when the first one is a secret: the person runs it, the agent never does. */
function secretSteps(row: PluginPromptRow): string {
  return `The next step is a secret, and it stays with me. Give me \`${row.command}\` to run in my terminal, do not run it yourself, and never ask me for the value. Once I say it is set, run \`${row.verify}\` from the repository root. If it names another setting, hand me a secret the same way and set any other value with the command it prints, then run it again and tell me what it reports.`;
}

/** The steps from an install or a first sync. */
function commandSteps(row: PluginPromptRow): string {
  const verify =
    row.verify === row.command
      ? "Tell me what it reports."
      : `When the steps are done, run \`${row.verify}\` and tell me what it reports.`;
  return `From the repository root, run \`${row.command}\` and follow the steps it prints. Installing a package waits for my yes. A token or other secret stays with me, so give me the exact \`repowise config set-secret\` command it names to run in my terminal, and never ask me for the value. ${verify}`;
}

/**
 * A prompt that has the agent connect one plugin: run the first step, follow
 * the steps it prints, hand any secret back to the person as the exact
 * `repowise config set-secret` command, then verify. An install waits for a
 * yes, as `repowise plugins add` does without `--yes`.
 */
export function buildPluginAiPrompt(row: PluginPromptRow, flavor: AiPromptFlavor = "generic"): string {
  const why = row.evidence ? ` It is suggested here because repowise found ${row.evidence}.` : "";
  const steps = row.command.startsWith(PERSON_RUNS_PREFIX) ? secretSteps(row) : commandSteps(row);
  return [
    REPO_ROLE[flavor],
    `Connect ${row.title} to repowise for this repository. ${row.unlocks.trim()}${why}`,
    steps,
  ].join("\n\n");
}
