"""The user's Claude Code permission rule for a shell command, as the agent wrote it.

The rewrite hook replaces a command with ``repowise distill <command>``, and
Claude Code matches its permission rules against the command a hook returns,
not the one the agent wrote. A rule such as ``Bash(make *)`` therefore stops
matching once the command is wrapped. :func:`user_rule_for` answers on the
original instead, so the hook can pass a denied or asked command through
untouched and mirror an allow rule onto the rewrite.

This mirrors Claude Code's documented matching. Deny and ask lean toward a
match wherever the two could differ, because a false match only costs a
rewrite; allow leans the other way, because a false match would approve
something the user did not:

- settings files: user (``$CLAUDE_CONFIG_DIR`` or ``~/.claude``, plus the
  server-managed cache there), project and local (``.claude/settings.json`` and
  ``settings.local.json`` in the working directory, the project directory and
  every folder above them), and the file-based managed policy with its
  ``managed-settings.d`` drop-ins. Allow rules count from every one of them,
  as in Claude Code;
- ``Bash(...)`` and ``PowerShell(...)`` rules, a bare tool name, and a
  tool-name glob such as ``*`` (deny and ask only). An allow rule counts only
  for the tool it names, as in Claude Code; deny and ask count for both;
- each subcommand of a chain or pipeline. Deny and ask match any subcommand, as
  written and again with leading ``VAR=value`` assignments, the wrappers Claude
  Code strips (``timeout``, ``nice``, ``nohup``, ...) and quotes removed. Allow
  needs every subcommand to match, as written.

Ceilings: an MDM or registry policy is not read, so a rule delivered only that
way is enforced by Claude Code on the rewritten command, which is not the same
text; the upgrade path is reading those stores per platform. And Claude Code
holds the allow rules of a committed ``.claude/settings.json`` until you trust
the folder, which this module cannot see cheaply (trust lives in the large,
often rewritten ``~/.claude.json``), so it honours them as a trusted folder
would. A hook only runs in a session Claude Code started there, so in practice
the folder has been trusted; reading the trust record is the upgrade path.

Stdlib only, like the rest of the hook's hot path.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
from typing import TYPE_CHECKING

from repowise.cli.shell_lexer import parse_redirect, tokenize

if TYPE_CHECKING:
    from collections.abc import Callable


#: The Claude Code tools that carry a shell command.
_SHELL_TOOLS = ("Bash", "PowerShell")
#: The tool whose allow rules apply, by the dialect of the command.
_TOOL_OF_SHELL = {"posix": "Bash", "powershell": "PowerShell"}
#: Claude Code's rule lists, strictest first.
_LISTS = ("deny", "ask", "allow")
#: Wrappers Claude Code strips before matching a Bash rule.
_PLAIN_WRAPPERS = frozenset({"time", "nohup", "command", "builtin", "noglob"})
_VALUED_WRAPPER_FLAGS = frozenset({"-n", "-s", "-k", "-i", "-o", "-e"})
_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_]\w*=")
_RULE_RE = re.compile(r"^(?P<tool>[^(]+?)(?:\((?P<content>.*)\))?$", re.DOTALL)
_MAX_WALK = 40


def _managed_dir() -> str:
    if sys.platform == "darwin":
        return "/Library/Application Support/ClaudeCode"
    if os.name == "nt":
        return os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "ClaudeCode")
    return "/etc/claude-code"


def _user_dir() -> str:
    custom = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    return (
        os.path.expanduser(custom) if custom else os.path.join(os.path.expanduser("~"), ".claude")
    )


def _project_dirs(starts: list[str]) -> list[str]:
    """Every folder from each start up to the filesystem root, once each."""
    seen: dict[str, None] = {}  # ordered, and O(1) to test
    for start in starts:
        if not start:
            continue
        current = os.path.abspath(start)
        for _ in range(_MAX_WALK):
            seen.setdefault(current)
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
    return list(seen)


def settings_files(cwd: str, repo_root: str | None) -> list[str]:
    """The settings files whose permission rules can apply to a command in *cwd*."""
    user = _user_dir()
    files = [os.path.join(user, n) for n in ("settings.json", "remote-settings.json")]
    starts = [cwd, os.environ.get("CLAUDE_PROJECT_DIR", ""), repo_root or ""]
    for folder in _project_dirs(starts):
        files.append(os.path.join(folder, ".claude", "settings.json"))
        files.append(os.path.join(folder, ".claude", "settings.local.json"))
    managed = _managed_dir()
    files.append(os.path.join(managed, "managed-settings.json"))
    drop_ins = os.path.join(managed, "managed-settings.d")
    try:
        names = sorted(os.listdir(drop_ins))
    except OSError:
        names = []
    files.extend(
        os.path.join(drop_ins, n) for n in names if n.endswith(".json") and not n.startswith(".")
    )
    return files


def _file_rules(path: str) -> dict[str, list[str]]:
    """The rule lists in one settings file; empty when it is absent or broken.

    Claude Code skips a file it cannot parse, so its rules are not in force
    there either.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    permissions = data.get("permissions") if isinstance(data, dict) else None
    if not isinstance(permissions, dict):
        return {}
    rules: dict[str, list[str]] = {}
    for key in _LISTS:
        entries = permissions.get(key)
        if isinstance(entries, list):
            rules[key] = [e for e in entries if isinstance(e, str)]
    return rules


def _collect_rules(cwd: str, repo_root: str | None) -> dict[str, list[str]]:
    rules: dict[str, list[str]] = {key: [] for key in _LISTS}
    for path in settings_files(cwd, repo_root):
        for key, entries in _file_rules(path).items():
            rules[key].extend(entries)
    return rules


def _shell_patterns(
    rules: list[str], tools: tuple[str, ...], *, tool_globs: bool = False
) -> tuple[bool, list[str]]:
    """``(matches_everything, content patterns)`` of the rules for *tools*."""
    patterns: list[str] = []
    for rule in rules:
        match = _RULE_RE.match(rule.strip())
        if match is None:
            continue
        tool, content = match.group("tool").strip(), match.group("content")
        if content is None:
            # A bare tool name, or (deny and ask only) a glob such as `*`.
            if tool in tools or (
                tool_globs and any(fnmatch.fnmatchcase(n, tool) for n in tools)
            ):
                return True, []
            continue
        if tool not in tools:
            continue
        if content.strip() in ("", "*"):
            return True, []
        patterns.append(content)
    return False, patterns


def _pattern_matches(pattern: str, text: str, *, ignore_case: bool = True) -> bool:
    """Claude Code's Bash rule match: ``*`` is any text, ``:*`` a trailing one.

    A trailing `` *`` that is the rule's only wildcard also matches the bare
    command (``ls *`` matches ``ls``). Case is ignored for deny and ask, as
    PowerShell rules ignore it; for Bash that can only add matches.
    """
    if pattern.endswith(":*"):
        pattern = pattern[:-2] + " *"
    if "*" not in pattern:
        return pattern.lower() == text.lower() if ignore_case else pattern == text
    if pattern.endswith(" *") and pattern.count("*") == 1:
        regex = re.escape(pattern[:-2]) + r"(?: .*)?"
    else:
        regex = ".*".join(re.escape(part) for part in pattern.split("*"))
    flags = re.DOTALL | (re.IGNORECASE if ignore_case else 0)
    return re.fullmatch(regex, text, flags) is not None


def _subcommands(command: str) -> list[list[str]]:
    """The words of each simple command in *command*, redirects removed."""
    segments: list[list[str]] = [[]]
    skip_target = False
    for token in tokenize(command):
        if token.kind == "arg":
            if skip_target:
                skip_target = False
                continue
            word = token.text.lstrip("({").rstrip(")}")
            if word:
                segments[-1].append(word)
        elif token.kind == "redirect":
            skip_target = parse_redirect(token.text)[1]
        else:
            segments.append([])
    return [s for s in segments if s]


def _drop_wrapper(words: list[str]) -> None:
    """Remove one leading wrapper, with its options, from *words* in place."""
    head = words[0]
    if head in _PLAIN_WRAPPERS or _is_bare_xargs(words):
        words.pop(0)
    elif head in ("nice", "stdbuf", "timeout"):
        words.pop(0)
        _drop_options(words)
        if head == "timeout" and words:
            words.pop(0)  # the duration


def _is_bare_xargs(words: list[str]) -> bool:
    return words[0] == "xargs" and len(words) > 1 and not words[1].startswith("-")


def _drop_options(words: list[str]) -> None:
    """Drop leading options, and the value of those that take one, in place."""
    while words and words[0].startswith("-"):
        # `nice -n 5`, `timeout -s KILL`, `timeout -k 5`, `stdbuf -o L`
        if words.pop(0) in _VALUED_WRAPPER_FLAGS and words:
            words.pop(0)


def _strip_wrappers(words: list[str]) -> list[str]:
    """Drop leading assignments and the wrappers Claude Code looks through."""
    words = list(words)
    for _ in range(8):
        before = len(words)
        while words and _ASSIGNMENT_RE.match(words[0]):
            words.pop(0)
        if not words:
            break
        _drop_wrapper(words)
        if len(words) == before:
            break
    return words


def _forms(command: str) -> set[str]:
    """Every text a rule is matched against for *command*."""
    forms = {command.strip()}
    for words in _subcommands(command):
        for variant in (words, _strip_wrappers(words)):
            if variant:
                forms.add(" ".join(variant))
                forms.add(" ".join(w.replace('"', "").replace("'", "") for w in variant))
    return forms


def _any_match(rules: list[str], forms: set[str]) -> bool:
    everything, patterns = _shell_patterns(rules, _SHELL_TOOLS, tool_globs=True)
    return everything or any(_pattern_matches(p, f) for p in patterns for f in forms)


def _all_allowed(rules: list[str], command: str, shell: str) -> bool:
    """Whether every subcommand of *command*, as written, matches an allow rule."""
    everything, patterns = _shell_patterns(rules, (_TOOL_OF_SHELL[shell],))
    if everything:
        return True
    subcommands = _subcommands(command)
    return bool(subcommands) and all(
        any(_pattern_matches(p, " ".join(words), ignore_case=False) for p in patterns)
        for words in subcommands
    )


def allowed_segment_matcher(
    cwd: str, repo_root: str | None = None, shell: str = "posix"
) -> Callable[[list[str]], bool] | None:
    """A test of whether one simple command, as written, matches an allow rule.

    For a chain :func:`user_rule_for` calls allowed only when every part is
    covered; the hook also approves a chain whose other parts are read-only,
    which it judges itself, so it asks per segment. None when there are no
    allow rules for the tool of *shell*, or the rules cannot be read.
    """
    try:
        everything, patterns = _shell_patterns(
            _collect_rules(cwd, repo_root)["allow"], (_TOOL_OF_SHELL[shell],)
        )
    except Exception:
        return None
    if everything:
        return lambda words: True
    if not patterns:
        return None
    return lambda words: any(
        _pattern_matches(p, " ".join(words), ignore_case=False) for p in patterns
    )


def user_rule_for(
    command: str, cwd: str, repo_root: str | None = None, shell: str = "posix"
) -> str | None:
    """``"deny"``, ``"ask"``, ``"allow"`` or None: the user's rule for *command*.

    Precedence is Claude Code's, deny over ask over allow. Deny and ask match
    when any subcommand does; allow only when every subcommand does. Never
    raises: a failure reads as ``"ask"``, which leaves the command unrewritten
    and Claude Code's own rules in charge.
    """
    try:
        rules = _collect_rules(cwd, repo_root)
        forms = _forms(command)
        for key in ("deny", "ask"):
            if rules[key] and _any_match(rules[key], forms):
                return key
        if rules["allow"] and _all_allowed(rules["allow"], command, shell):
            return "allow"
        return None
    except Exception:
        return "ask"
