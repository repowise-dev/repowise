import type { ErrorGroup, ErrorRun } from "@repowise-dev/types/runtime-evidence";

import { formatNumber } from "../../lib/format";
import { bulletList, closingSections, joinSections, preamble, repoSuffix, type AiPromptFlavor } from "./shared";

// ─────────────────────────────────────────────────────────────────────
// One production error group (the Errors table's row handoff)
// ─────────────────────────────────────────────────────────────────────

const PARTS = {
  source:
    "Repowise joined the production error group below to this repository: the error tracker's counts for the window, and one sample event's stack, route and release, matched to indexed functions at that release.",
  open: "the function it was raised in, the route's handler and the tests that cover it",
  mcpTail:
    "Call `get_context([\"<raised_in>\"], include=[\"errors\"])` for the function and every group raised in it, then read its body at the path:start-end that reply names and call `get_risk([file])` before editing.",
};

const CONSTRAINTS = [
  "The counts cover the window; the stack, route and release are one sample event's. Do not read the sample as every event.",
  "Read the code as it was at the sample's release before you trust a line number: `git show <release>:<file>`.",
  "Reproduce the error in a test before changing the code, and keep the test.",
  "Fix the cause, not the symptom: do not swallow the exception to make it go away.",
  "Run the tests that cover the function before and after the change.",
];

const EXPECTED = [
  "1. Why it fails: the input or state that raises it, grounded in the code at the sample's release.",
  "2. The change, and the test that failed before it and passes after.",
  "3. Whether other routes or callers reach the same failure.",
];

/** "GET /api/users/{id}", or null when the sample named no route. */
export function errorRoute(group: Pick<ErrorGroup, "method" | "route">): string | null {
  if (!group.route) return null;
  return group.method ? `${group.method} ${group.route}` : group.route;
}

function window(run: ErrorRun | undefined): string | null {
  const { start, end } = run?.window ?? {};
  if (!start || !end) return null;
  const [from, to] = [start.slice(0, 10), end.slice(0, 10)];
  return from === to ? from : `${from} to ${to}`;
}

function counts(group: ErrorGroup, run: ErrorRun | undefined): string {
  const events = `${formatNumber(group.count)} event${group.count === 1 ? "" : "s"}`;
  const users =
    group.users != null ? `, ${formatNumber(group.users)} user${group.users === 1 ? "" : "s"}` : "";
  const over = window(run);
  const env = run ? ` in \`${run.environment}\`` : "";
  return `${events}${users}${over ? ` over ${over}` : ""}${env}`;
}

function testsLine(group: ErrorGroup): string | null {
  if (group.tests == null) return null;
  if (group.tests.length === 0) return "Tests: none found for the function it was raised in.";
  const label =
    group.tests_basis === "per_test_map"
      ? "Tests that ran it"
      : group.tests_basis === "call_graph"
        ? "Nearest tests by call graph"
        : "Tests";
  return `${label}: ${group.tests.map((t) => `\`${t}\``).join(", ")}`;
}

function raisedLine(group: ErrorGroup, reason: string | null | undefined): string {
  if (!group.raised_in) {
    return `Raised in: no function named (${reason ?? group.raised_reason ?? "unknown"}). Find it from the type and the route.`;
  }
  const line = group.raised_line ? `, line ${group.raised_line} at the sample's release` : "";
  return `Raised in: \`${group.raised_in}\`${line}.`;
}

export interface BuildErrorGroupPromptOptions {
  group: ErrorGroup;
  /** The run the group was read from, for its workload, environment and window. */
  run: ErrorRun | undefined;
  /** The plain-words reason a group names no function, when it names none. */
  reason?: string | null;
  flavor?: AiPromptFlavor;
  repoName?: string;
}

/**
 * The question the prompt opens on: "Why does GET /x fail with KeyError in
 * production?" for an unhandled error, "raise" otherwise: a handled one may
 * have served its request.
 */
export function errorGroupQuestion(group: ErrorGroup, run: ErrorRun | undefined): string {
  const env = run?.environment ?? "production";
  const route = errorRoute(group);
  const verb = group.handled === false ? "fail with" : "raise";
  return route
    ? `Why does \`${route}\` ${verb} \`${group.type}\` in ${env}?`
    : `Why is \`${group.type}\` raised in ${env}?`;
}

export function buildErrorGroupPrompt({
  group,
  run,
  reason,
  flavor = "generic",
  repoName,
}: BuildErrorGroupPromptOptions): string {
  const route = errorRoute(group);
  const handler =
    group.handler && group.handler !== group.raised_in
      ? `Route handler: \`${group.handler}\`.`
      : null;
  return joinSections([
    preamble(flavor, PARTS),
    "",
    `\n## ${errorGroupQuestion(group, run)}${repoSuffix(repoName)}`,
    "",
    bulletList([
      `Error: \`${group.type}\`${group.handled === false ? ", unhandled" : ""}; ${counts(group, run)}.`,
      run ? `Workload: \`${run.workload}\`.` : null,
      raisedLine(group, reason),
      route ? `Route: \`${route}\` (the sample's).` : null,
      handler,
      group.on_stack.length > 0
        ? `Also on the sample's stack: ${group.on_stack.map((s) => `\`${s}\``).join(", ")}.`
        : null,
      group.sample_commit
        ? `Sample release: \`${group.sample_commit}\`.`
        : "Sample release: not set, so line numbers are not tied to a commit.",
      testsLine(group),
    ]),
    "",
    ...closingSections(CONSTRAINTS, EXPECTED),
  ]);
}
