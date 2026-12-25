"""The hosted plugin we submit to the Claude plugin directory stays submittable.

The directory runs an automatic policy check, and for an organization that is
not Verified it refuses a plugin that installs from a custom package source,
reads a secret from the user's machine, runs an MCP server locally, ships any
hook, grants ``allowed-tools`` beyond Read, Grep, Glob and LS, or runs install
steps. The full plugin in ``plugins/claude-code`` was refused on all of those, so
``plugins/claude-directory`` is the hosted-only variant, and each test below is
one of those rules. A red run here is a refusal the portal would otherwise
report six hours after the push.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
PLUGIN = ROOT / "plugins" / "claude-directory"

#: What the check accepts in ``allowed-tools`` without Verified.
_ALLOWED_TOOLS = {"Read", "Grep", "Glob", "LS"}
#: Markdown, JSON and the icon. Anything else is code or a package file.
_ALLOWED_SUFFIXES = {".md", ".json", ".png"}
#: Install steps the check reads as running a package source on the user's machine.
#: Case-sensitive, as commands are typed, so prose ("Go run it") never matches.
_INSTALL_STEP = re.compile(
    r"\b(pip3?|pipx|uv|npm|pnpm|yarn|bun|brew|cargo)\s+(tool\s+)?(install|add)\b"
    r"|\b(npx|uvx|bunx)\s+\S|\bpnpm\s+dlx\b|\bnpm\s+exec\b"
    r"|\bgit\s+clone\b|\bcurl\b[^\n]*\|\s*(ba|z)?sh\b"
)
#: An environment variable the agent would expand; `$ARGUMENTS` is the command's own input.
_ENV_VAR = re.compile(r"\$(?!ARGUMENTS\b)[A-Z][A-Z0-9_]{2,}")
#: plugin.json carries metadata only. Component paths, hooks, servers and
#: userConfig are what the check judges, and this folder declares them by files.
_MANIFEST_KEYS = {
    "name",
    "displayName",
    "description",
    "version",
    "author",
    "homepage",
    "repository",
    "license",
    "icon",
    "documentationUrl",
    "supportUrl",
    "privacyPolicyUrl",
    "termsOfServiceUrl",
    "keywords",
}


def _files() -> list[Path]:
    return sorted(p for p in PLUGIN.rglob("*") if p.is_file())


def _text_files() -> list[Path]:
    return [p for p in _files() if p.suffix in {".md", ".json"}]


def _frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), path
    return yaml.safe_load(text.split("---", 2)[1]) or {}


def _components() -> list[Path]:
    """Every Markdown file Claude Code loads as a command, skill or agent."""
    return [p for p in _files() if p.suffix == ".md" and p.name != "README.md"]


def _manifest() -> dict:
    return json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))


def test_the_plugin_is_hosted_and_named_apart_from_the_full_one() -> None:
    manifest = _manifest()
    # Not "repowise": both plugins installed side by side would otherwise share
    # the `/repowise:` commands and the `mcp__plugin_repowise_repowise__` tools.
    assert manifest["name"] == "repowise-hosted"
    assert manifest["version"]
    assert set(manifest) <= _MANIFEST_KEYS, set(manifest) - _MANIFEST_KEYS
    # The only JSON besides the manifest is the remote server; no .lsp.json.
    assert {p.name for p in _files() if p.suffix == ".json"} == {"plugin.json", ".mcp.json"}


def test_no_package_source_package_file_or_install_step() -> None:
    """Finding 1 (custom registry or package source) and finding 6 (install steps)."""
    for path in _files():
        assert path.suffix in _ALLOWED_SUFFIXES, f"{path} is not Markdown, JSON or the icon"
        assert path.name not in {
            "package.json",
            "package-lock.json",
            "npm-shrinkwrap.json",
            ".npmrc",
        }, path
    for path in _text_files():
        match = _INSTALL_STEP.search(path.read_text(encoding="utf-8"))
        assert match is None, f"{path} has an install step: {match.group(0)!r}"


def test_no_secret_is_read_from_the_machine() -> None:
    """Finding 2: no userConfig, no headers or env, no variable expansion anywhere."""
    assert "userConfig" not in json.dumps(_manifest())
    for path in _text_files():
        text = path.read_text(encoding="utf-8")
        assert "${" not in text, path
        assert _ENV_VAR.search(text) is None, f"{path}: {_ENV_VAR.search(text).group(0)}"


def test_the_only_mcp_server_is_remote() -> None:
    """Finding 3: a remote server with a type and a public https URL, nothing local."""
    manifest = _manifest()
    assert "mcpServers" not in manifest and "lspServers" not in manifest
    servers = json.loads((PLUGIN / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert servers == {"repowise": {"type": "http", "url": "https://api.repowise.dev/mcp"}}


def test_no_hooks_of_any_kind() -> None:
    """Finding 4: every hook type is refused, so none ships."""
    assert "hooks" not in _manifest()
    assert not (PLUGIN / "hooks").exists()
    assert not any(p.name == "hooks.json" for p in _files())


@pytest.mark.parametrize("path", _components(), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_allowed_tools_stay_within_read_grep_glob_ls(path: Path) -> None:
    """Finding 5: no other tool, and no pattern, path or URL inside a grant."""
    frontmatter = _frontmatter(path)
    assert frontmatter.get("description"), path
    # A skill or command can declare its own hooks, and finding 4 refuses those too.
    assert "hooks" not in frontmatter, path
    raw = frontmatter.get("allowed-tools")
    if raw is None:
        return
    tools = [t.strip() for t in (raw if isinstance(raw, list) else str(raw).split(","))]
    assert set(tools) <= _ALLOWED_TOOLS, f"{path}: {tools}"


def test_every_command_and_skill_names_the_repo() -> None:
    """The account-wide endpoint needs `repo` on every call, so each says where it comes from."""
    paths = sorted((PLUGIN / "commands").glob("*.md")) + sorted(
        (PLUGIN / "skills").glob("*/SKILL.md")
    )
    assert len(paths) == 13 + 6
    for path in paths:
        text = path.read_text(encoding="utf-8")
        if path.stem == "repos":  # list_repos is the one call that takes no repo
            continue
        assert ".git/config" in text and "list_repos" in text, path
