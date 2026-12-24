"""Render the agent support matrix at ``docs/agent/INTEGRATIONS.md`` from the code.

Two numbers in this repo have a long history of being wrong in public: which
agents we support at what depth, and how many MCP tools we expose. Both were
hand-written in a dozen places, so both drifted the moment a target or a tool
landed. Six artifacts said "ten MCP tools" against a live surface of eleven, and
the README contradicted itself two hundred lines apart.

So neither is written by hand here. The tiers come from
:func:`repowise.cli.agent_targets.types.derive_tier`, the capability columns come
from each descriptor's declared install methods, and the tool counts come from
the live MCP registry. A new agent or a new tool changes this document by being
registered, and :mod:`tests.unit.cli.test_agent_matrix` fails when the file on
disk disagrees.

Render discipline, the same as ``scripts/gen_plugin_content.py`` and for the same
reason: fixed section order, sorted iteration where the order is not already
declared, LF newlines, and never a timestamp, a version or a generator banner in
the output. A file that changes when nothing changed cannot be a golden.

Run ``python scripts/gen_agent_matrix.py`` to write, ``--check`` to report drift
without writing.
"""

from __future__ import annotations

import argparse
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "agent" / "INTEGRATIONS.md"

#: Prose width. Only paragraphs whose text is computed are wrapped here; the
#: hand-authored lines are wrapped as written, because reflowing them through
#: ``textwrap`` would rewrite the file every time a sentence changed length.
_WRAP = 84

# The script runs standalone as well as under pytest, so make the workspace
# packages importable either way. Harmless when they are already installed.
for _pkg in ("cli", "core", "server"):
    _src = ROOT / "packages" / _pkg / "src"
    if _src.is_dir() and str(_src) not in sys.path:
        sys.path.insert(0, str(_src))


# ---------------------------------------------------------------------------
# Hand-authored copy
# ---------------------------------------------------------------------------

#: Hosts served by the Paste-config tier: we write nothing and maintain nothing,
#: ``repowise agents print-config`` emits a snippet they can paste. There is no
#: descriptor to derive this from, by definition. The golden test does check
#: that nothing here collides with a registered target, so promoting one of
#: these to a real integration and forgetting to delete the line is caught.
PASTE_CONFIG_HOSTS: tuple[str, ...] = (
    "Cline",
    "Zed",
    "Continue",
    "Gemini CLI",
    "JetBrains AI Assistant",
    "Amp",
)

TIER_BLURBS: dict[str, tuple[str, str]] = {
    "full": (
        "Full",
        "MCP tools, a managed instructions file, skills, slash commands, hooks on "
        "tool calls, and learning from past session transcripts.",
    ),
    "good": (
        "Good",
        "MCP tools, plus an instructions file or skills that tell the agent when to use them.",
    ),
    "basic": (
        "Basic",
        "MCP tools only. Nothing tells the agent when to use them, so ask for repowise by name.",
    ),
    "paste-config": (
        "Paste-config",
        "You paste the MCP server entry into the host's config yourself.",
    ),
}

#: The page about each agent beside this one, for the agents that have one.
GUIDES: dict[str, str] = {
    "claude-code": "CLAUDE_CODE_COMMANDS.md",
    "codex": "CODEX.md",
    "vscode": "VSCODE.md",
    "opencode": "OPENCODE.md",
    "hermes": "HERMES.md",
}


# ---------------------------------------------------------------------------
# Derived data
# ---------------------------------------------------------------------------


def agent_rows() -> list[dict]:
    """One row per registered target, in registry order.

    Only the static fields. ``registry.describe_agents`` is the projection the
    CLI reads, and it deliberately reports ``present`` / ``method`` /
    ``registrations``, which describe the machine the command ran on. A checked
    in document rendered from those would differ per developer and fail its own
    ``--check`` on the next machine.
    """
    from repowise.cli.agent_targets import registry
    from repowise.cli.agent_targets.types import Capability, derive_tier
    from repowise.core.agents.identity import identity_for_target_id

    rows: list[dict] = []
    for target in registry.all_targets():
        # Split by who manages the method rather than unioning every
        # capability, because "Claude Code has slash commands" and "repowise
        # installs Claude Code's slash commands" are different claims and only
        # the first is true. The host plugin ships those.
        by_manager: dict[str, set[Capability]] = {"repowise": set(), "host": set()}
        for method in target.methods:
            key = "host" if method.managed_by == "host" else "repowise"
            by_manager[key] |= set(method.provides)
        identity = identity_for_target_id(target.id)
        rows.append(
            {
                "id": target.id,
                "display_name": target.display_name,
                "docs_url": target.docs_url,
                "tier": derive_tier(target).value,
                "direct": by_manager["repowise"],
                "host": by_manager["host"],
                "hook_adapter": target.hook_adapter,
                "session_adapter": target.session_adapter,
                "capture_adapter": target.capture_adapter,
                "indexing_provider": identity.indexing_provider if identity else None,
            }
        )
    return rows


def tool_counts() -> dict[str, int]:
    """The live MCP tool surface, straight from the registry.

    ``ensure_full_surface`` is what makes the count honest: tool modules import
    lazily, so a registry read without it reports however many tools happened to
    be imported already.
    """
    from repowise.core.registry import mcp_tool_registry
    from repowise.core.registry.tool_selection import CORE, LEAN, resolve_enabled_tools
    from repowise.server.mcp_server import ensure_full_surface

    ensure_full_surface()
    entries = mcp_tool_registry.entries()
    default_names = resolve_enabled_tools(entries, is_workspace=False)
    # Every count goes through the resolver the server itself uses, including
    # the lean ones. Counting ``LEAN_TOOLS`` directly looks equivalent and is
    # not: the resolver drops a lean name the registry no longer carries, so a
    # renamed tool would leave the published "six tools" claiming a surface the
    # server had quietly trimmed to five.
    single_repo = len(default_names)
    workspace = len(resolve_enabled_tools(entries, is_workspace=True))
    return {
        "total": len(entries),
        "single_repo": single_repo,
        # The README and the hero image count the *flagship* tools, which is a
        # narrower and deliberate claim: the task-shaped ones the pitch is
        # about. It is the default surface minus the discovery utilities, and
        # it is derived here rather than typed, so a twelfth default tool moves
        # the README too. Docs keep the precise surface numbers.
        "flagship": len([entry for entry in entries if entry.tier == "canonical"]),
        "workspace": workspace,
        # The delta is published in its own right ("adds two more"), so it is
        # derived rather than written as a literal next to a derived total.
        "workspace_extra": workspace - single_repo,
        "opt_in": len([entry for entry in entries if not entry.default]),
        "core": len(resolve_enabled_tools(entries, is_workspace=False, override=CORE)),
        "core_workspace": len(resolve_enabled_tools(entries, is_workspace=True, override=CORE)),
        "lean": len(resolve_enabled_tools(entries, is_workspace=False, override=LEAN)),
        "lean_workspace": len(resolve_enabled_tools(entries, is_workspace=True, override=LEAN)),
    }


#: Complete through twenty, not just the values in use today. A partial map is
#: a landmine: the counts here feed a module-scope constant and a parametrize
#: argument in the golden test, so a missing entry is a *collection* error that
#: takes down the very drift guards that exist to say which files to edit. The
#: first tool to push a count to twelve, or the renamed lean tool this file
#: warns about elsewhere, would have hit exactly that.
_WORDS = {
    0: "zero",
    1: "one",
    2: "two",
    3: "three",
    4: "four",
    5: "five",
    6: "six",
    7: "seven",
    8: "eight",
    9: "nine",
    10: "ten",
    11: "eleven",
    12: "twelve",
    13: "thirteen",
    14: "fourteen",
    15: "fifteen",
    16: "sixteen",
    17: "seventeen",
    18: "eighteen",
    19: "nineteen",
    20: "twenty",
}


def spell(count: int) -> str:
    """*count* as an English word, for prose that spells small numbers out.

    Raises past twenty rather than falling back to the digits: the artifacts
    this guards say "eleven MCP tools", and a silent switch to "21 MCP tools"
    mid-sentence is the kind of drift that goes unnoticed for twenty-four
    releases. Past twenty the prose wants rewriting by a person anyway.
    """
    if count not in _WORDS:
        raise ValueError(
            f"no spelled form for {count}. Prose that spells a number this large reads "
            "badly; rewrite the sentence, or extend _WORDS in scripts/gen_agent_matrix.py."
        )
    return _WORDS[count]


# ---------------------------------------------------------------------------
# Render
# ---------------------------------------------------------------------------

#: Column caption, and the capability it reads. A row key instead means the
#: column is derived from that field (an adapter or provider name), not from a
#: declared capability.
_COLUMNS: tuple[tuple[str, str], ...] = (
    ("MCP", "mcp"),
    ("Hooks", "hooks"),
    ("Skills", "skills"),
    ("Commands", "commands"),
    ("Instructions", "instructions"),
    ("Transcripts", "session_adapter"),
    ("Indexing", "indexing_provider"),
    ("Attribution", "capture_adapter"),
)


def _cell(row: dict, capability: str) -> str:
    if capability in row:
        return "Yes" if row[capability] else "No"
    from repowise.cli.agent_targets.types import Capability

    wanted = Capability(capability)
    if wanted in row["direct"]:
        return "Yes"
    if wanted in row["host"]:
        return "Plugin"
    return "No"


def _matrix_table(rows: list[dict]) -> str:
    header = "| Agent | Tier | " + " | ".join(name for name, _ in _COLUMNS) + " |"
    rule = "|---|---|" + "---|" * len(_COLUMNS)
    lines = [header, rule]
    for row in rows:
        name = row["display_name"]
        if row["docs_url"]:
            name = f"[{name}]({row['docs_url']})"
        cells = [_cell(row, capability) for _, capability in _COLUMNS]
        tier = TIER_BLURBS[row["tier"]][0]
        lines.append(f"| {name} | {tier} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _join_names(names: list[str]) -> str:
    """``A``, ``A and B``, ``A, B and C`` — a real list, at any length.

    The first version of this handled one name and read as a grammar error at
    two ("VS Code and Cursor sits at Good"), which is the shape of drift a
    generated document is supposed to make impossible. Verb agreement is the
    caller's, because only it knows whether the sentence needs one.
    """
    if len(names) < 3:
        return " and ".join(names)
    return ", ".join(names[:-1]) + f" and {names[-1]}"


def _connect_table(rows: list[dict]) -> str:
    lines = ["| Agent | Target | Guide |", "|---|---|---|"]
    for row in rows:
        guide = GUIDES.get(row["id"])
        cell = f"[{guide}]({guide})" if guide else ""
        lines.append(f"| {row['display_name']} | `{row['id']}` | {cell} |")
    return "\n".join(lines)


def _tier_list() -> str:
    return "\n".join(
        f"- **{title}.** {body}" for title, body in (TIER_BLURBS[key] for key in TIER_BLURBS)
    )


def render() -> str:
    rows = agent_rows()
    counts = tool_counts()
    good = [row["display_name"] for row in rows if row["tier"] == "good"]
    hooked = [row["display_name"] for row in rows if row["tier"] == "good" and row["hook_adapter"]]

    parts = [
        "# Agent integrations",
        "",
        "<!-- Generated by scripts/gen_agent_matrix.py. Do not edit by hand: run",
        "     `python scripts/gen_agent_matrix.py` after changing a descriptor. -->",
        "",
        "Connect your coding agent to repowise with one command. Run it in a repository",
        "you have indexed with `repowise init`:",
        "",
        "```bash",
        "repowise agents add --target=cursor --yes   # any target from the table below",
        "```",
        "",
        "Then restart the agent. `repowise init` already connects Claude Code and VS Code,",
        "so they need nothing more.",
        "",
        _connect_table(rows),
        "",
        "`repowise agents` lists every agent and whether it is connected here, and",
        "`repowise doctor` checks that the server starts. Codex reads the config only in a",
        "folder you have trusted: run `codex` once in the repository and accept.",
        "",
        "To use a repository hosted on repowise.dev instead of a local index, add",
        "`--hosted` ([details](../reference/CLI_REFERENCE.md#repowise-agents)).",
        "",
        "## What each agent gets",
        "",
        _matrix_table(rows),
        "",
        "`Yes` means repowise sets it up. `Plugin` means the repowise plugin for that",
        "agent brings it. `No` means there is no such integration.",
        "",
        "- **Hooks** add context to tool calls or shorten noisy commands ([HOOKS.md](HOOKS.md)).",
        "- **Instructions** is a managed file that tells the agent when to use repowise.",
        "- **Transcripts** means repowise can learn from past sessions on your machine.",
        "- **Indexing** means the agent's own CLI can write the wiki, with your existing",
        "  login and no API key. It is used only when you pick it in `init` or pass",
        "  `--provider`. Semantic search still needs an",
        "  [embedder](../reference/CONFIG.md#embeddings-for-semantic-search).",
        "- **Attribution** means repowise can record the agent's edits as they happen, if",
        "  you turn that on ([ATTRIBUTION.md](../layers/ATTRIBUTION.md)).",
        "",
        "## Tiers",
        "",
        "The tier comes from what the code sets up for that agent.",
        "",
        _tier_list(),
        "",
    ]

    if good:
        exception = f", except on {_join_names(hooked)}" if hooked else ""
        parts += [
            "What the Good tier lacks:",
            "",
            f"- repowise does not see or shorten the agent's tool calls{exception},",
            "  where noisy shell commands are rewritten." if hooked else "  before they run.",
            "- It adds no context to search results or edits.",
            "- It learns nothing from the session afterwards.",
            "",
        ]

    parts += [
        "## Any other MCP client",
        "",
        "Print the server entry and paste it into the config your client reads:",
        "",
        "```bash",
        "repowise agents print-config claude-code   # prints, writes nothing",
        "```",
        "",
        "`claude-code` prints the plain `mcpServers` JSON most clients read. Clients differ",
        "in the key names and the file format, so pick the id closest to yours: `codex`",
        "prints TOML and `hermes` prints YAML. This is the way to connect",
        f"{_join_names(list(PASTE_CONFIG_HOSTS))}.",
        "",
        "## Which tools the agent sees",
        "",
        textwrap.fill(
            f"Claude Code lists **{spell(counts['single_repo'])}** tools "
            f"({spell(counts['workspace'])} in a workspace). Other clients load every tool "
            f"description on every request, so they list the **{spell(counts['core'])}** core "
            f"tools ({spell(counts['core_workspace'])} in a workspace). "
            "`repowise config set mcp.tools standard` lists the full set everywhere. "
            "Profiles, single tools and per-client settings: "
            "[MCP_TOOLS.md](MCP_TOOLS.md#configuring-the-tool-surface).",
            width=_WRAP,
            break_on_hyphens=False,
        ),
        "",
        "## Adding an agent",
        "",
        "To add support for a new agent, follow",
        "[Recipe B](../architecture/agent-platform.md#recipe-b-adding-an-integration-target).",
        "To let an agent's CLI write the wiki, follow",
        "[Recipe A](../architecture/agent-platform.md#recipe-a-adding-an-indexing-backend).",
        "",
    ]
    return "\n".join(parts).rstrip("\n") + "\n"


def rendered_files() -> dict[Path, str]:
    """Every generated file, mapped to the text it should hold."""
    return {OUTPUT: render()}


# ---------------------------------------------------------------------------
# Write
# ---------------------------------------------------------------------------


def write_if_changed(path: Path, text: str) -> bool:
    """Write *text* as LF, and report whether it moved the file.

    Normalises the file's line endings before comparing, because this repo is
    checked out with ``core.autocrlf`` on Windows and an untouched generated
    file reads back as CRLF. Git stores LF either way.
    """
    if path.exists() and path.read_text(encoding="utf-8").replace("\r\n", "\n") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="report drift and exit non-zero instead of writing",
    )
    args = parser.parse_args(argv)

    files = rendered_files()
    drifted: list[Path] = []
    for path in sorted(files):
        text = files[path]
        if args.check:
            current = (
                path.read_text(encoding="utf-8").replace("\r\n", "\n") if path.exists() else None
            )
            if current != text:
                drifted.append(path)
        elif write_if_changed(path, text):
            drifted.append(path)

    verb = "stale" if args.check else "wrote"
    for path in drifted:
        print(f"{verb}: {path.relative_to(ROOT).as_posix()}")
    if args.check and drifted:
        print(
            f"\n{len(drifted)} generated file(s) disagree with the agent registry. "
            "Run: python scripts/gen_agent_matrix.py",
            file=sys.stderr,
        )
        return 1
    if not drifted:
        print("up to date" if args.check else "no changes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
