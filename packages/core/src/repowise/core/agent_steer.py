"""The line generated agent files lead with by default.

Keep imports lazy: the CLI imports this module on every invocation.

A block that listed the tools without saying to call one first moved almost
no agent, and MCP server instructions carrying the same text were not
followed, so the line lives in the files agents read.

There are two lines because hosts differ in how they take the text. Codex and
the other AGENTS.md readers already start with a Repowise call on
``AGENT_STEER``, although Codex shows the model one line for the server and
looks its tools up; stronger wording there only traded shell calls for more
tool calls and more tokens. The line says "MCP tool", because "Repowise tool"
beside shell commands was typed into the shell. Claude Code defers MCP tool schemas, so the generated text is all the
model has to go on, and a plain "call a tool first" was skipped by models that
open with Grep, run the CLI instead of the MCP tool, or hand exploration to a
subagent that never sees the file. ``AGENT_STEER_DEFERRED`` answers each of
those, scopes the MUST to questions about the code, lets a known file go
straight to the edit, and says to use what the tool returned rather than
re-read and re-grep it, which is where the extra tokens of a bare MUST went.
"""

#: For AGENTS.md readers and the shared block.
AGENT_STEER = (
    "For any question about this codebase, call a Repowise MCP tool first "
    "(get_answer for how/where/why questions, search_codebase for an identifier, "
    "get_context for callers or a file)."
)

#: For Claude Code, which defers MCP tool schemas: CLAUDE.md and its hook.
AGENT_STEER_DEFERRED = (
    "For any question about how, where or why this codebase works, or which files "
    "a task involves, you MUST call a Repowise MCP tool first (get_answer for "
    "how/where/why questions, search_codebase for an identifier, get_context for "
    "callers or a file) before Grep, find or reading files, and pass this rule on in "
    "any subagent brief. Use what it returns: open a cited file only for lines it did "
    "not show, and skip Grep when it marks a list complete. To edit a file you already "
    "know, go straight to it."
)


def call_first_enabled() -> bool:
    """Whether to steer project AGENTS.md readers and startup hooks in this process."""
    import os

    value = os.environ.get("REPOWISE_NO_CALL_FIRST")
    if not value:
        return True
    from repowise.core.settings import TRUTHY

    return value.strip().lower() not in TRUTHY
