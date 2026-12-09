"""Whether a shell command matches one of the user's Claude Code deny or ask rules.

The rewrite hook replaces a command with ``repowise distill <command>``, and
Claude Code matches its permission rules against the command a hook returns,
not the one the agent wrote. A rule such as ``Bash(make *)`` in ``deny`` or
``ask`` therefore stops matching once the command is wrapped. The hook asks
this module first and leaves a matching command alone, so Claude Code sees
the original and its own rule decides.

This mirrors Claude Code's documented matching, leaning toward a match
wherever the two could differ, because a false match only costs a rewrite:

- every settings file Claude Code reads rules from: user (``$CLAUDE_CONFIG_DIR``
  or ``~/.claude``, plus the server-managed cache there), project and local
  (``.claude/settings.json`` and ``settings.local.json`` in the working
  directory, the project directory and every folder above them), and the
  file-based managed policy with its ``managed-settings.d`` drop-ins;
- ``Bash(...)`` and ``PowerShell(...)`` rules alike, a bare tool name, and a
  tool-name glob such as ``*``;
- each subcommand of a chain or pipeline, as written and again with leading
  ``VAR=value`` assignments, the wrappers Claude Code strips (``timeout``,
  ``nice``, ``nohup``, ...) and quotes removed.

Ceiling: an MDM or registry policy is not read, so a deny rule delivered only
that way is enforced by Claude Code on the rewritten command, which is not the
same text. The upgrade path is reading those stores per platform.

Stdlib only, like the rest of the hook's hot path.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sys

from repowise.cli.shell_lexer import parse_redirect, tokenize

#: The Claude Code tools that carry a shell command.
_SHELL_TOOLS = ("Bash", "PowerShell")
#: The rule lists that must keep matching the command as the agent wrote it.
_GUARDED_LISTS = ("deny", "ask")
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
    files = [os.path.join(user, name) for name in ("settings.json", "remote-settings.json")]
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


def _guarded_rules(path: str) -> list[str]:
    """The deny and ask rules in one settings file; none when it is absent or broken.

    Claude Code skips a file it cannot parse, so its rules are not in force
    there either.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    permissions = data.get("permissions") if isinstance(data, dict) else None
    if not isinstance(permissions, dict):
        return []
    rules: list[str] = []
    for key in _GUARDED_LISTS:
        entries = permissions.get(key)
        if isinstance(entries, list):
            rules.extend(e for e in entries if isinstance(e, str))
    return rules


def _shell_patterns(rules: list[str]) -> tuple[bool, list[str]]:
    """``(matches_everything, content patterns)`` of the rules for a shell tool."""
    patterns: list[str] = []
    for rule in rules:
        match = _RULE_RE.match(rule.strip())
        if match is None:
            continue
        tool, content = match.group("tool").strip(), match.group("content")
        if content is None:
            # A bare tool name, or a tool-name glob such as `*`.
            if any(fnmatch.fnmatchcase(name, tool) for name in _SHELL_TOOLS):
                return True, []
            continue
        if tool not in _SHELL_TOOLS:
            continue
        if content.strip() in ("", "*"):
            return True, []
        patterns.append(content)
    return False, patterns


def _pattern_matches(pattern: str, text: str) -> bool:
    """Claude Code's Bash rule match: ``*`` is any text, ``:*`` a trailing one.

    A trailing `` *`` that is the rule's only wildcard also matches the bare
    command (``ls *`` matches ``ls``). Case is ignored, as PowerShell rules
    ignore it; for Bash that can only add matches.
    """
    if pattern.endswith(":*"):
        pattern = pattern[:-2] + " *"
    if "*" not in pattern:
        return pattern.lower() == text.lower()
    if pattern.endswith(" *") and pattern.count("*") == 1:
        regex = re.escape(pattern[:-2]) + r"(?: .*)?"
    else:
        regex = ".*".join(re.escape(part) for part in pattern.split("*"))
    return re.fullmatch(regex, text, re.DOTALL | re.IGNORECASE) is not None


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


def matches_guarded_rule(command: str, cwd: str, repo_root: str | None = None) -> bool:
    """True when a Claude Code deny or ask rule matches *command* as written.

    Never raises: a failure reads as a match, which leaves the command
    unrewritten and Claude Code's own rules in charge.
    """
    try:
        rules: list[str] = []
        for path in settings_files(cwd, repo_root):
            rules.extend(_guarded_rules(path))
        if not rules:
            return False
        everything, patterns = _shell_patterns(rules)
        if everything:
            return True
        if not patterns:
            return False
        forms = _forms(command)
        return any(_pattern_matches(p, f) for p in patterns for f in forms)
    except Exception:
        return True
