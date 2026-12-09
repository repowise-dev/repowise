"""Standalone entry point for the ``repowise-rewrite`` PreToolUse hook.

Fires before every shell command an AI agent runs and decides whether to
rewrite it to ``repowise distill <command>`` so the agent sees a compact,
errors-first rendering instead of the raw flood. ``classify`` only ever
rewrites a closed set of recognized command families
(test/lint/build/git/search/listing/log) that survive the bailouts below,
so the rewrite is always ``repowise distill <recognized command>``, never an
arbitrary command smuggled behind the wrapper.

Permission: by default a rewrite carries no permission decision, so the
agent's own permission flow applies to it. A command that one of the user's
Claude Code deny or ask rules matches is never rewritten (see
``claude_rules``), because Claude Code matches rules against the rewritten
text. Only the user's ``~/.repowise/config.yaml`` can set ``permission:
allow``; a repo's ``.repowise/config.yaml`` can only ask or turn rewriting
off, since it arrives with every clone. A family set to ``off`` is never
rewritten.

Hot-path discipline (this fires on EVERY Bash tool call):

  - Module scope imports nothing beyond the stdlib; the adapter modules it
    pulls in are stdlib-only too. No click, no repowise.core, no DB.
  - Classification is a static regex table plus an ignore-list — the
    expensive routing (content sniffing, store writes) happens later inside
    ``repowise distill``, whose latency hides behind the wrapped command.
  - Any failure, any unrecognized payload, any ambiguity → exit 0 with no
    output, which the agent treats as "run the command unchanged".

Bailouts — commands never rewritten:

  - stdout redirection, background ``&``, substitution (backticks,
    ``$(``), multi-line commands: the wrapper would change shell
    semantics. ``shell_lexer`` decides this structurally, so an operator
    that only *looks* like one because it sits inside quotes
    (``git commit -m "fix a|b"``) is not a bailout;
  - anything containing ``$``: a wrapped command is expanded by distill's
    shell rather than this one, and an unexported variable is empty there;
  - watch/follow modes (``--watch``, ``tail -f``): long-running,
    interactive by design;
  - the ignore-list of trivial or interactive commands (cd, echo, vim, …);
  - anything already invoking ``repowise``.

Compound commands, in the POSIX dialect, are rewritten when every top-level
segment is separately safe — see ``_chain_families``. ``a && b``,
``a; b``, and ``a | b`` are wrapped whole, as one single-quoted token, so
the operators bind inside distill's own shell and the exit code and
ordering are the shell's, unchanged. A trailing ``2>&1`` is stripped first
(distill merges stderr into its capture anyway), and a stderr redirect
anywhere in the chain is preserved as written.
"""

from __future__ import annotations

import os.path
import re
import sys
import tempfile

# Stdlib-only module by design (see hot-path discipline above) — safe to
# import at module scope. (No pathlib: it costs double-digit milliseconds
# of interpreter startup, which this hook pays on every Bash call.)
from repowise.cli.agent_adapters.base import (
    SHELL_POSIX,
    SHELL_POWERSHELL,
    RewriteResult,
    hook_source_for,
)

# Free at module scope, and it has to be here rather than lazy: this module's
# import is where the ledger's clock starts, so a firing's recorded cost covers
# the whole invocation. Its own scope is ``os`` and ``time`` — sqlite3 is
# deferred into the writer, so a command that bails never opens a database.
from repowise.cli.hook_ledger import BAILED, REWRITTEN
from repowise.cli.shell_lexer import (
    READONLY_SEGMENT_TOOLS,
    SAFE_FINAL_TOOLS,
    analyze_pipeline,
    is_plain_stdin_filter,
    is_read_only_segment,
    parse_redirect,
    tokenize,
)

# ---------------------------------------------------------------------------
# Command normalization — a hot-path mirror of
# ``repowise.core.distill.router.normalize_command``. Duplicated on purpose:
# importing the core router would pull the package __init__ (structlog, the
# engine) into every Bash call. ``test_rewrite_hook.py`` asserts the two stay
# behaviorally identical over a command table; update both together.
# ---------------------------------------------------------------------------

_WRAPPER_RE = re.compile(
    r"^(?:"
    r"uv run|uvx|npx|pnpm exec|pnpm dlx|yarn dlx|poetry run|pipenv run|hatch run|"
    r"python3? -m|py -m|"
    r"cmd(?:\.exe)? /c"
    r")\s+",
    re.IGNORECASE,
)
_ENV_ASSIGN_RE = re.compile(r"^\w+=\S+\s+")
_WHOLE_QUOTED_RE = re.compile(r'^"([^"]*)"$')
_EXE_PATH_RE = re.compile(r'^(?:"[^"]*[\\/]|\S*[\\/])(?P<exe>[\w.-]+?)(?:\.exe)?(?:")?(?=\s|$)')


def _normalize(command: str) -> str:
    """Mirror of ``router.normalize_command`` — keep the two in step.

    The hook cannot import ``repowise.core`` (hot-path discipline, see the
    module docstring), so this is a deliberate copy rather than a shared
    helper. Any fix here belongs there too.
    """
    cmd = command.strip()
    for _ in range(4):
        previous = cmd
        cmd = _ENV_ASSIGN_RE.sub("", cmd)
        # Strip the exe path *inside* the loop and before the wrapper table:
        # a wrapper invoked by path (".venv/Scripts/python.exe -m pytest")
        # only looks like a wrapper once the path is gone. Running this once
        # at the end left "python -m pytest", whose first token is on the
        # ignore-list, so every path-invoked test and lint run passed through.
        cmd = _EXE_PATH_RE.sub(lambda m: m.group("exe"), cmd)
        cmd = _WRAPPER_RE.sub("", cmd)
        quoted = _WHOLE_QUOTED_RE.match(cmd)
        if quoted:
            cmd = quoted.group(1).strip()
        if cmd == previous:
            break
    return cmd.lower()


# ---------------------------------------------------------------------------
# Classification table. Family names MUST match the registered filter names
# in ``repowise.core.distill`` — the per-family permission config keys off
# them, and ``repowise distill`` routes by the same families.
# ---------------------------------------------------------------------------

FAMILY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # A hot-path mirror of ``repowise.core.test_commands.DISTILL_TEST_RE``,
    # the one "runs tests" predicate: this hook may not import
    # ``repowise.core``. ``test_test_commands.py`` asserts the two patterns
    # are the same string; change both together.
    (
        "test_output",
        re.compile(
            r"^(?:pytest\b|py\.test\b|jest\b|vitest\b|cargo(?:\.exe)? (?:test|nextest)\b|"
            r"go(?:\.exe)? test\b|(?:npm(?:\.cmd)?|pnpm|yarn) (?:test|run test)\b)"
        ),
    ),
    (
        "lint_output",
        re.compile(
            r"^(eslint\b|biome (?:check|lint)\b|ruff\b(?!\s+format)|flake8\b|pylint\b|mypy\b|"
            r"cargo clippy\b|golangci-lint\b|npm run lint\b|pnpm (?:run )?lint\b|"
            r"yarn (?:run )?lint\b|next lint\b)"
        ),
    ),
    (
        "build_output",
        re.compile(
            r"^(?:npm(?:\.cmd)? (?:run|run-script) "
            r"(?:build(?::[\w.-]+)?|type-check|typecheck|compile)(?=\s|$)|"
            r"(?:pnpm|yarn) (?:run )?build(?::[\w.-]+)?(?=\s|$)|"
            r"tsc\b|cargo (?:build|check)\b|go (?:build|vet)\b|"
            r"make\b|vite build|webpack\b|next build|dotnet build\b|"
            r"gradle\b|mvn\b)"
        ),
    ),
    (
        "install_output",
        re.compile(
            r"^(pip3? install\b|pipx install\b|"
            r"uv (?:pip )?(?:install|sync|add)|poetry (?:install|add|lock)|"
            r"npm (?:install|ci|i)\b|pnpm (?:install|add|i)\b|yarn (?:install|add)|"
            r"cargo install|brew install|bundle install|composer install)"
        ),
    ),
    (
        "infra_plan",
        re.compile(
            r"^(?:terraform|tofu) plan\b|^helm diff\b|^helm upgrade\b"
            r"(?=.*\s--dry-run(?:=(?:client|server|true))?(?=\s|$))"
        ),
    ),
    ("git_status", re.compile(r"^git status\b(?!.*--porcelain)")),
    # `git log -p` prints diffs, which the hunk renderer keeps; the log
    # renderer would reduce them to subject lines.
    ("git_diff", re.compile(r"^git log\b.*\s(?:-p|--patch|-u)(?=\s|$)")),
    ("git_log", re.compile(r"^git log\b")),
    # `gh pr diff` emits a plain unified diff, so it distills as one. Only
    # this one gh subcommand is listed: `gh` at large includes mutations
    # (pr merge, pr close), and a rewrite is auto-allowed.
    ("git_diff", re.compile(r"^git (?:diff|show)\b(?!.*--stat)|^gh pr diff\b")),
    # The engine has had a git_diff_stat filter since the hunk filter started
    # skipping --stat; the hook had no pattern that could route to it, so a
    # diffstat was the one git shape that always passed through raw.
    ("git_diff_stat", re.compile(r"^git (?:diff|show)\b(?=.*--stat)")),
    ("search_results", re.compile(r"^(rg\b|grep\b|egrep\b|fgrep\b|git grep\b)")),
    ("file_listing", re.compile(r"^(ls\b|tree\b|find\b|fd\b|git ls-files\b)")),
    ("logs", re.compile(r"^(tail\b|journalctl\b|docker logs\b|kubectl logs\b|cat\b.*\.log\b)")),
    # One whole file and nothing else. `_file_read_gate` decides whether this
    # particular file is worth it before anything is rewritten.
    ("file_read", re.compile(r"^cat\s+[^\s|;&<>-][^\s|;&<>]*$")),
)

#: First tokens that are never worth wrapping: trivial, mutating, or
#: interactive. Checked before the regex table as a fast bail.
IGNORED_FIRST_TOKENS = frozenset(
    {
        # trivial / mutating
        "cd",
        "echo",
        "printf",
        "mkdir",
        "rmdir",
        "rm",
        "mv",
        "cp",
        "touch",
        "pwd",
        "which",
        "where",
        "whoami",
        "hostname",
        "date",
        "env",
        "set",
        "export",
        "unset",
        "source",
        "alias",
        "exit",
        "true",
        "false",
        "sleep",
        "kill",
        "chmod",
        "chown",
        "ln",
        "test",
        # interactive / fullscreen
        "vim",
        "vi",
        "nvim",
        "nano",
        "emacs",
        "less",
        "more",
        "top",
        "htop",
        "ssh",
        "man",
        "watch",
        "python",
        "python3",
        "node",
        "irb",
    }
)

# A stderr-merge suffix is the one redirection distill preserves for free:
# it captures both streams and interleaves them, so `cmd 2>&1` and
# `repowise distill cmd` (with the outer shell applying the now-vacuous
# 2>&1 to distill's own empty stderr) see the same bytes. Stripped before
# the lexer runs so `pytest 2>&1 | grep FAIL` still classifies as pytest.
_STDERR_MERGE_RE = re.compile(r"\s+2>&1(?=\s|$)")

# The one thing re-quoting cannot make safe. Everything else that used to
# bail here (`"`, `'`, `\`) is a *quoting* problem, and `_single_quote`
# solves quoting exactly; `$` is an *evaluation-timing* problem, which it
# does not. The wrapped token is expanded by distill's shell rather than the
# outer one, and a shell variable that was never exported is empty there.
# Measured on 7 days of this repo's transcripts: admitting `$` would have
# added 545 tokens on top of 55,517, so the timing question does not pay for
# itself.
_EXPANSION_CHAR = "$"

#: Segment heads a wrapped chain may contain freely: read-only, not
#: interactive, and carrying no output anyone wants filtered. Deliberately
#: NOT ``IGNORED_FIRST_TOKENS``, which also holds rm/mv/chmod/kill — those
#: are ignored because wrapping them is pointless, not because they are safe
#: to auto-allow inside something larger.
_INERT_SEGMENT_TOKENS = frozenset({"cd", "echo", "printf", "pwd", "true", ":"})

#: Ops that only sequence commands. A bare ``&`` (background) is absent on
#: purpose: distill would capture the output of a job that has not run yet.
_CHAIN_OPS = frozenset({"&&", "||", ";"})

# The PowerShell dialect keeps the blunt character bail, quoted or not. Two
# reasons, and both belong to the dialect rather than to the host:
#
#   - PowerShell has no backslash escape, so a Windows path ending in ``\``
#     does not extend a quoted run the way the POSIX rules here assume, and
#     the lexer would split the command in a place PowerShell would not.
#   - Defense in depth on the renderer. A PowerShell-dialect command is still
#     handed to the system shell by ``distill``, and
#     ``command_runner.render_command`` caret-escapes what it gives cmd.exe but
#     still has to refuse a couple of shapes outright (a ``%NAME%`` cmd would
#     expand, an embedded newline). A rewrite is auto-allowed, so this side
#     stays conservative rather than depending on the far side getting every
#     case right.
#
# This used to key on ``os.name`` instead, which declined every compound
# command on a Windows host — including the ones the agent's Bash tool wrote
# for bash, 2,203 commands worth 738,123 tokens over 30 days, 97.5% of them
# for this one reason. The premise was real: ``distill`` ran everything
# through cmd.exe. What removes it is ``distill`` reading the dialect back
# out of the ``--source`` label and running a POSIX-dialect command in the
# POSIX shell it was written for.
_PS_SHELL_METACHAR_RE = re.compile(r"[|&;<>`^\n]|\$\(")


def _split_safe_tail(command: str, shell: str = SHELL_POSIX) -> tuple[str, bool] | None:
    """Split *command* into (classifiable head, needs_inner_shell).

    Returns None when the command carries shell syntax the wrapper can't
    preserve. ``needs_inner_shell`` is True for the safe-pipeline shape
    (``cmd | grep FAIL``): the caller must pass the whole command to
    ``repowise distill`` as one quoted token so the pipe executes inside
    distill's own shell rather than binding to the wrapper.

    The structural decisions (chaining, substitution, redirects, how many
    stages, which tool ends the pipeline) come from ``shell_lexer``; what is
    left here is the policy the lexer deliberately does not own — the
    stderr-merge carve-out, the PowerShell-dialect gate, and the quoting
    rules for the one shape that gets re-quoted.
    """
    declawed = _STDERR_MERGE_RE.sub("", command.strip())
    if shell == SHELL_POWERSHELL and _PS_SHELL_METACHAR_RE.search(declawed):
        return None
    pipeline = analyze_pipeline(declawed)
    if pipeline is None or pipeline.redirects:
        # Every redirect other than the stderr merge already stripped above
        # would change what the wrapper captures.
        return None
    if pipeline.final_tool is None:
        return pipeline.producer, False
    # A pipeline is re-quoted as one token. `_single_quote` makes the quoting
    # itself airtight, so only re-expansion is left to bail on.
    if shell == SHELL_POWERSHELL or _EXPANSION_CHAR in command:
        return None
    return pipeline.producer, True


def _single_quote(command: str) -> str:
    """POSIX single-quote *command* so a shell re-reads it verbatim.

    ``shlex.quote`` in one line, inlined rather than imported: this module
    fires on every Bash tool call and its docstring commits to a stdlib-only,
    minimal-import scope. A single-quoted run ends at the next ``'``, so the
    only escape needed is to close, emit a literal quote, and reopen.
    """
    return "'" + command.replace("'", "'\\''") + "'"


def _chain_families(command: str) -> tuple[str, ...] | None:
    """Families of a chain whose every segment is safe to wrap wholesale.

    ``_split_safe_tail`` handles one simple command and the single-pipe
    shape. Anything else -- ``a && b``, ``a; b``, a pipeline with more than
    one producer -- used to bail outright, and that bail is where most of the
    unrealised savings sit: on 7 days of this repo's transcripts, 89% of the
    tokens ``repowise saved --missed`` reports were declined for command
    shape, not for being unrecognized.

    A chain is admitted only when *every* top-level segment is one of:

      - a command ``_classify_head`` recognizes (the same closed set a lone
        command must be in),
      - an inert builtin (``_INERT_SEGMENT_TOKENS``),
      - a read-only invocation of ``sed``/``cat``/``wc``/``sort``
        (``is_read_only_segment`` -- the *form* is checked, not the name,
        because ``sed -i`` and ``sort -o`` write),
      - a bare stdin filter on the right of a pipe (``SAFE_FINAL_TOOLS``),

    and at least one segment is recognized. That rule is the whole safety
    argument: a rewrite is auto-allowed, and wrapping a chain of things the
    agent could already run approval-free grants it nothing new. One
    unrecognized segment -- ``git status && ./deploy.sh`` -- and the whole
    command passes through, because wrapping it would auto-allow the part
    nobody vetted.

    A chain is POSIX shell syntax by construction, so callers check the
    dialect before asking and there is no host test here — the host never
    decided it. ``distill`` reads the same dialect back off the ``--source``
    label and runs the wrapped token through that shell, so the operators
    mean on the far side what they mean here.

    Returns None when the chain is not admissible; otherwise the recognized
    families in order, whose first element names the rewrite.
    """
    declawed = _STDERR_MERGE_RE.sub("", command.strip())
    if _EXPANSION_CHAR in declawed:
        return None

    segments: list[list[str]] = [[]]
    piped_from: set[int] = set()
    skip_next_arg = False
    for token in tokenize(declawed):
        if token.kind == "arg":
            if skip_next_arg:  # a redirect target, not part of the command
                skip_next_arg = False
                continue
            segments[-1].append(token.text)
        elif token.kind == "op":
            if token.text not in _CHAIN_OPS:
                return None  # background &, substitution, backtick, newline
            segments.append([])
        elif token.kind == "pipe":
            if token.text != "|":  # `|&` also pipes stderr
                return None
            segments.append([])
            piped_from.add(len(segments) - 1)
        elif token.kind == "redirect":
            # stdout redirects send the output somewhere distill will never
            # see. A stderr redirect only decides whether distill's
            # errors-first rendering has errors to lead with, which is the
            # caller's business either way.
            #
            # Both halves are asked of the parsed token rather than its text.
            # `startswith("2")` called `21>` a stderr redirect, so
            # `git diff 21>f` truncated `f` inside a command classified as a
            # git diff; and skipping the next word unconditionally swallowed
            # a real argument whenever the redirect carried its own target,
            # which reached across the `&&` into the following segment.
            descriptor, takes_target = parse_redirect(token.text)
            if descriptor != "2":
                return None
            skip_next_arg = takes_target
    if skip_next_arg:
        return None  # trailing redirect with no target: malformed, bail

    families: list[str] = []
    for index, segment in enumerate(segments):
        if not segment:
            continue
        head = " ".join(segment)
        normalized = _normalize(head)
        if not normalized:
            # An assignment with nothing after it (`FOO=bar`) normalizes
            # away. It sets state the wrapped shell would not share.
            return None
        first = normalized.split(None, 1)[0]
        if first in _INERT_SEGMENT_TOKENS:
            continue
        if first in READONLY_SEGMENT_TOOLS:
            # Read-only `sed`/`cat`/`wc`/`sort`. Inert for the same reason the
            # builtins above are: the agent could already run them, so
            # wrapping a chain containing one grants nothing. Unlike those,
            # the tool is only inert in *some* invocations -- `sed -i` and
            # `sort -o` write -- so the form is checked rather than the name,
            # and an unlisted flag declines the whole chain.
            if not is_read_only_segment(segment):
                return None
            continue
        if index in piped_from and first in SAFE_FINAL_TOOLS:
            # grep/tail are both producer families and stdin filters, and on
            # the right of a pipe they are the latter -- so this has to be
            # judged before `_classify_head`, which would happily call
            # `grep -f patterns.txt` a search and wave it through. Membership
            # is not the test either: `grep -f` reads a pattern file and
            # `tail -F` never closes the pipe. Ask the lexer, which owns both.
            if not is_plain_stdin_filter(segment):
                return None
            continue
        family = _classify_head(head)
        if family is None:
            return None
        families.append(family)
    return tuple(families) or None


def _chain_or_file_read(command: str) -> tuple[str, ...] | None:
    """:func:`_chain_families`, plus ``cd <dir> && cat <file>`` as a file read.

    That pair is how agents read a whole file. Inside a chain a read-only
    ``cat`` is inert, so the pair is recognized here instead.
    """
    families = _chain_families(command)
    if families or _EXPANSION_CHAR in command:
        return families
    tokens = list(tokenize(command.strip()))
    if (
        [t.kind for t in tokens] == ["arg", "arg", "op", "arg", "arg"]
        and tokens[0].text == "cd"
        and tokens[2].text in ("&&", ";")
        and _classify_head(f"{tokens[3].text} {tokens[4].text}") == "file_read"
    ):
        return ("file_read",)
    return None


# Watch/follow modes are long-running; wrapping them buffers forever.
_WATCH_RE = re.compile(r"--watch(?:all)?\b|--looponfail\b|(?:^|\s)-f\b.*\.log\b|--follow\b")

# Every tool in the `logs` family can stream instead of returning, and the
# flag that does it is bare `-f`/`-F` far more often than it is `--follow`.
# `_WATCH_RE` only catches the `-f` form when a literal `.log` follows, which
# misses `journalctl -f`, `docker logs -f web`, and `tail -f /var/log/syslog`.
# Checking this per-family keeps `-f` meaning what it means elsewhere
# (`make -f Makefile`, `docker compose -f x.yml` stay rewritable).
_FOLLOW_FLAG_RE = re.compile(r"(?:^|\s)(?:-[a-z]*[fF]|--follow)(?:[\s=]|$)")
_STREAMING_FAMILIES = frozenset({"logs"})

# PowerShell cmdlets all follow the Verb-Noun shape (Get-ChildItem,
# Select-Object, ForEach-Object, …), so a Verb-Noun first token is a safe
# fast bail — PS-native pipelines and object output don't survive wrapping
# anyway. The only dashed token among the distill families is exempted.
_PS_CMDLET_RE = re.compile(r"^[a-z]+-[a-z]")
_DASHED_TOOL_TOKENS = frozenset({"golangci-lint"})

# `find`/`fd` sit in the listing family, but these flags turn a listing into
# an arbitrary-command runner: `find . -name '*.tmp' -exec rm {} \;` is a
# delete, not an `ls`. A rewrite is auto-allowed, so a command that merely
# *starts* like something recognized must not inherit that approval. Kept
# per-tool because the spellings collide with unrelated flags elsewhere
# (`-x` is fd's exec, and also `pytest -x`, which stays rewritable).
_ACTION_FLAG_RES = (
    ("find", re.compile(r"(?:^|\s)-(?:exec(?:dir)?|ok(?:dir)?|delete)(?:\s|$)")),
    ("fd", re.compile(r"(?:^|\s)(?:-[xX]|--exec(?:-batch)?)(?:\s|$)")),
)


def classify(command: str, shell: str = SHELL_POSIX) -> str | None:
    """Return the distill family for *command*, or None to pass through.

    *shell* is the dialect the command was written for — the same value
    :func:`decide` takes, and for the same reason: a chain is POSIX syntax,
    so it is only ever offered to the POSIX dialect.
    """
    if not command:
        return None
    split = _split_safe_tail(command, shell)
    if split is not None:
        return _classify_head(split[0])
    if shell == SHELL_POWERSHELL:
        return None
    families = _chain_or_file_read(command)
    return families[0] if families else None


def _classify_head(head_command: str) -> str | None:
    """Family for an already syntax-vetted command (no bailout checks)."""
    normalized = _normalize(head_command)
    if not normalized or normalized.startswith("repowise"):
        return None
    first = normalized.split(None, 1)[0]
    if first in IGNORED_FIRST_TOKENS or (
        _PS_CMDLET_RE.match(first) and first not in _DASHED_TOOL_TOKENS
    ):
        return None
    if _WATCH_RE.search(normalized):
        return None
    for tool, action_re in _ACTION_FLAG_RES:
        if first == tool and action_re.search(normalized):
            return None
    for family, pattern in FAMILY_PATTERNS:
        if pattern.match(normalized):
            if family in _STREAMING_FAMILIES and _FOLLOW_FLAG_RE.search(normalized):
                return None
            return family
    return None


# ---------------------------------------------------------------------------
# Per-repo config — ``distill.commands`` block in .repowise/config.yaml
# ---------------------------------------------------------------------------

_VALID_PERMISSIONS = ("ask", "allow")
# ``repowise.core.distill.config.PERMISSION_OFF_ALIASES`` plus a bare YAML
# ``off``; spelled here so importing the hook loads nothing from core.
_OFF_VALUES = ("off", "deny", "disable", "disabled", "none", False)


def _find_repo_root(cwd: str) -> str | None:
    try:
        current = os.path.realpath(cwd or ".")
        home = os.path.realpath(os.path.expanduser("~"))
        temp_root = os.path.realpath(tempfile.gettempdir())
    except OSError:
        return None
    for _ in range(20):
        # ~/.repowise is the *user-level* config dir, not a repo opt-in —
        # without this guard every directory under $HOME would classify as
        # a repowise repo and get its commands rewritten. The system temp
        # ROOT gets the same treatment: a .repowise there is always a stray
        # artifact (a tool that indexed with cwd=$TMP), never an opt-in, and
        # it would otherwise capture every temp-dir cwd on the machine.
        # Repos legitimately created UNDER either directory still match.
        if current not in (home, temp_root):
            if os.path.isdir(os.path.join(current, ".repowise")):
                return current
            # A linked worktree with no index of its own takes its main
            # checkout's opt-in, config and ledger. Distilling does not read
            # the index, so nothing here describes the wrong tree.
            if os.path.isfile(os.path.join(current, ".git")):
                from pathlib import Path

                from repowise.cli._helpers.paths import borrowed_index_base

                base = borrowed_index_base(Path(current))
                if base is not None:
                    return str(base)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return None


def _load_commands_config(repo_root: str) -> tuple[bool, str | None, dict]:
    """:func:`_read_commands_config` for the repo's ``.repowise/config.yaml``."""
    return _read_commands_config(os.path.join(repo_root, ".repowise", "config.yaml"))


def _read_commands_config(config_path: str) -> tuple[bool, str | None, dict]:
    """Return (enabled, permission, per-family overrides) from one config file.

    ``permission`` is None when the file does not set one. Missing file,
    missing yaml, malformed yaml → enabled, no permission, no overrides.
    """
    distill = _read_distill_block(config_path)
    if distill is None:
        return True, None, {}
    from repowise.core.settings.model import flag

    enabled = flag(distill.get("enabled"), True)
    permission, families = None, {}
    commands = distill.get("commands")
    if isinstance(commands, dict):
        if not flag(commands.get("enabled"), True):
            enabled = False
        raw_permission = commands.get("permission")
        if raw_permission in _OFF_VALUES:
            enabled = False
        elif raw_permission in _VALID_PERMISSIONS:
            permission = raw_permission
        raw_families = commands.get("families")
        if isinstance(raw_families, dict):
            families = raw_families
    return enabled, permission, families


def _read_distill_block(config_path: str) -> dict | None:
    """The ``distill:`` mapping in *config_path*; None when absent or unreadable."""
    try:
        with open(config_path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return None
    try:
        import yaml  # type: ignore[import-untyped]

        data = yaml.safe_load(text) or {}
    except Exception:
        return None
    distill = data.get("distill") if isinstance(data, dict) else None
    return distill if isinstance(distill, dict) else None


def _user_config_path() -> str:
    """``~/.repowise/config.yaml``: the one file that can grant ``allow``."""
    return os.path.join(os.path.expanduser("~"), ".repowise", "config.yaml")


def _resolve_permission(
    repo_root: str, family: str, touched: tuple[str, ...]
) -> tuple[str | None, str | None]:
    """``(bail reason, permission)`` for a rewrite of *family* in *repo_root*.

    Two files speak, and they are not trusted alike. The user's
    ``~/.repowise/config.yaml`` is the only one that can grant ``allow``. The
    repo's ``.repowise/config.yaml`` travels with a clone, so it can only make
    things stricter: turn rewriting off, turn a family off, or ask. A repo
    ``allow`` is ignored (``repowise doctor`` says so). Either file can turn
    off every family the command touches, not just the one naming the rewrite,
    so ``git_diff: off`` cannot be bypassed by chaining a git diff behind
    anything still on.

    The permission is None unless a file decides it: the rewrite then carries
    no decision and the agent's own permission flow applies to it.
    """
    user = _read_commands_config(_user_config_path())
    repo = _load_commands_config(repo_root)
    if not (user[0] and repo[0]):
        return BAIL_DISABLED, None
    for _enabled, _permission, families in (user, repo):
        if any(families.get(name) in _OFF_VALUES for name in touched):
            return BAIL_FAMILY_OFF, None
    user_family = user[2].get(family)
    permission = user_family if user_family in _VALID_PERMISSIONS else user[1]
    if "ask" in (repo[1], repo[2].get(family)):
        permission = "ask"
    return None, permission


# First tokens that are PowerShell aliases or unix-flavored lookalikes
# (``ls`` → Get-ChildItem, ``cat`` → Get-Content, Windows ``find``/``tree``
# differ from their unix namesakes). Wrapping them through ``repowise
# distill``'s system-shell subprocess would change — or break — what runs,
# so PowerShell-sourced commands starting with these always pass through.
_PS_ALIAS_TOKENS = frozenset(
    {"ls", "dir", "cat", "type", "find", "fd", "tail", "head", "tree", "grep", "egrep", "fgrep"}
)


#: Why a command was not rewritten. One of these lands in the ledger for every
#: shell command the hook sees, so the shape of what passes through stops being
#: guesswork: an ``updatedInput`` rewrite is invisible in a transcript, and so
#: is a bail, which means the hook's whole population was previously unmeasured.
#:
#: ``no_repo`` is recorded for completeness and can never actually be written —
#: a command outside a repowise repo has no ledger to write to. Naming it is
#: cheaper than leaving a reader to wonder where those went.
BAIL_SHAPE = "shape"  # shell syntax the wrapper cannot preserve
BAIL_UNRECOGNIZED = "unrecognized"  # not a command family we distill
BAIL_PS_ALIAS = "ps_alias"  # PowerShell alias that would not survive a wrap
BAIL_NO_REPO = "no_repo"  # cwd is not inside a repowise repo
BAIL_DISABLED = "disabled"  # this repo turned command rewriting off
BAIL_FAMILY_OFF = "family_off"  # this family specifically is off
BAIL_PERMISSION = "permission"  # agent cannot honour the decided posture
BAIL_NO_DISTILL = "distill_not_on_path"  # `repowise` is not on PATH to run the rewrite
BAIL_FILE_READ = "file_read_skip"  # not a large file with indexed symbols
BAIL_REPEAT = "repeat"  # same command again right after its rewrite: runs raw
BAIL_USER_RULE = "user_rule"  # a Claude Code deny or ask rule matches the command

#: Families whose identical next command, right after a rewrite, runs raw: a
#: re-read of the same file says the outline was not enough. Not diffs: the
#: same `git diff` after an edit asks for the new state, not for raw bytes.
_REPEAT_RAW_FAMILIES = frozenset({"file_read"})
#: Sessions remembered in the repeat state file; older ones drop off.
_REPEAT_STATE_SESSIONS = 64


def _file_read_worth_it(command: str, cwd: str, repo_root: str) -> bool:
    """Whether a ``cat`` reads one large file the index holds symbols for.

    Imported here, not at module scope: only a ``cat`` candidate pays for it,
    and the module is stdlib-only (the distill filter shares it, so both read
    the same target).
    """
    from repowise.core.distill.cat_target import (
        MIN_FILE_LINES,
        MIN_OUTPUT_CHARS,
        has_indexed_symbols,
        locate_index,
        resolve_cat_path,
    )

    path = resolve_cat_path(command, cwd)
    if path is None:
        return False
    try:
        if os.path.getsize(path) < MIN_OUTPUT_CHARS:
            return False
        newlines = 0
        with open(path, "rb") as fh:
            while newlines < MIN_FILE_LINES:
                chunk = fh.read(65536)
                if not chunk:
                    return False
                newlines += chunk.count(b"\n")
    except OSError:
        return False
    located = locate_index(path)
    # Only a file in this repo's own index: the rewrite runs under this repo's
    # permission posture.
    if located is None or not _same_dir(os.path.dirname(os.path.dirname(located[0])), repo_root):
        return False
    return has_indexed_symbols(*located)


def _late_bail(
    family: str, command: str, cwd: str, repo_root: str, session_id: str
) -> str | None:
    """Why an allowed command of *family* still passes through, or None."""
    if family == "file_read" and not _file_read_worth_it(command, cwd, repo_root):
        return BAIL_FILE_READ
    if family in _REPEAT_RAW_FAMILIES and _is_repeat(repo_root, session_id, cwd, command):
        return BAIL_REPEAT
    # Pass through when the rewrite could not run. Ceiling: an install that is
    # only in an off-PATH venv gets no distill; the upgrade path is emitting
    # the absolute script path, quoted per shell dialect and agent. This reads
    # the hook's PATH; a shell profile that adds repowise only for the agent's
    # shell reads as missing, which costs the savings, never the command.
    if not _distill_on_path():
        return BAIL_NO_DISTILL
    return None


def _same_dir(a: str, b: str) -> bool:
    try:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
    except OSError:
        return False


def _repeat_state_path(repo_root: str) -> str:
    return os.path.join(repo_root, ".repowise", "rewrite_last.json")


def _load_repeat_state(repo_root: str) -> dict:
    import json

    try:
        with open(_repeat_state_path(repo_root), encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _save_repeat_state(repo_root: str, state: dict) -> None:
    import json

    try:
        with open(_repeat_state_path(repo_root), "w", encoding="utf-8") as fh:
            json.dump(state, fh)
    except OSError:
        return


def _is_repeat(repo_root: str, session_id: str, cwd: str, command: str) -> bool:
    """True when *command* is the one this session's last rewrite ran; forgets it."""
    if not session_id:
        return False
    state = _load_repeat_state(repo_root)
    if state.get(session_id) != [cwd, command.strip()]:
        return False
    del state[session_id]
    _save_repeat_state(repo_root, state)
    return True


def _remember_rewrite(repo_root: str, session_id: str, cwd: str, command: str) -> None:
    """Record the command a rewrite just compacted, so an identical next one runs raw."""
    if not session_id:
        return
    state = _load_repeat_state(repo_root)
    state.pop(session_id, None)
    state[session_id] = [cwd, command.strip()]
    for stale in list(state)[:-_REPEAT_STATE_SESSIONS]:
        del state[stale]
    _save_repeat_state(repo_root, state)


def _distill_on_path() -> bool:
    """Whether the bare ``repowise`` in a rewrite resolves on PATH.

    The hook itself runs from a pinned absolute path, so it fires even when
    the install lives only in a venv that is not on PATH; the rewritten
    command does not, and would fail with ``command not found``. Imported
    lazily so commands that never reach a rewrite skip it.
    """
    import shutil

    return shutil.which("repowise") is not None


def decide(
    command: str, cwd: str, shell: str = "posix", source: str | None = None
) -> RewriteResult | None:
    """Full decision: classification + bailouts + per-repo permission config.

    *source* overrides the ledger tag for agents with their own surface
    (``hook-codex``); by default it derives from the shell dialect.
    """
    return _decide(command, cwd, shell, source)[0]


def _decide(
    command: str,
    cwd: str,
    shell: str = "posix",
    source: str | None = None,
    session_id: str = "",
) -> tuple[RewriteResult | None, str, str | None]:
    """:func:`decide`, plus why it said no and which repo it was asked about.

    Split out rather than folded in because the hook has to *count* itself: the
    outcome and the repo root are what a ledger row needs, and the public
    ``decide`` contract is a result or None. On a rewrite the reason is the
    distill family, so one column carries both distributions.
    """
    split = _split_safe_tail(command, shell) if command else None
    chain: tuple[str, ...] = ()
    if split is not None:
        head_command, needs_inner_shell = split
        family = _classify_head(head_command)
        if family is None:
            return None, BAIL_UNRECOGNIZED, _find_repo_root(cwd)
        if shell == SHELL_POWERSHELL:
            first = _normalize(head_command).split(None, 1)[0]
            if first in _PS_ALIAS_TOKENS:
                return None, BAIL_PS_ALIAS, _find_repo_root(cwd)
    elif command and shell != SHELL_POWERSHELL:
        # A chain is POSIX shell syntax by construction (`&&`, `;`, `|`), so
        # it is only ever offered to the POSIX dialect.
        chain = _chain_or_file_read(command) or ()
        if not chain:
            return None, BAIL_SHAPE, _find_repo_root(cwd)
        family, needs_inner_shell = chain[0], True
    else:
        return None, BAIL_SHAPE, _find_repo_root(cwd)

    # Only act inside repos that opted into repowise; the hook is installed
    # globally, but a repo without .repowise/ gets untouched commands.
    repo_root = _find_repo_root(cwd)
    if repo_root is None:
        return None, BAIL_NO_REPO, None

    config_bail, permission = _resolve_permission(repo_root, family, chain or (family,))
    if config_bail is not None:
        return None, config_bail, repo_root
    # Claude Code matches its rules against the command a hook returns, so a
    # deny or ask rule written for `make` no longer matches the wrapped
    # command. Leave such a command alone and the rule decides it.
    from repowise.cli.claude_rules import matches_guarded_rule

    if matches_guarded_rule(command, cwd, repo_root):
        return None, BAIL_USER_RULE, repo_root
    late_bail = _late_bail(family, command, cwd, repo_root, session_id)
    if late_bail is not None:
        return None, late_bail, repo_root

    # The --source tag lands in the savings ledger so `repowise saved
    # --by source` can tell hook surfaces apart from direct CLI use — and,
    # for the two labels derived from the dialect, it is also how `distill`
    # knows which shell to run the command in. Derived through the shared
    # helper rather than spelled here, so the writer and the reader cannot
    # drift apart.
    if source is None:
        source = hook_source_for(shell)
    # A pipeline or chain is passed as ONE quoted token so its operators bind
    # inside distill's shell (distill re-runs a single token verbatim, through
    # the shell the `--source` label names) instead of binding to the wrapper.
    # Single quotes, so the inner shell reads the token back byte for byte;
    # `$` already bailed, so nothing in it re-expands.
    wrapped = _single_quote(command.strip()) if needs_inner_shell else command.strip()
    # The reason on a rewrite is the family: one ledger column then carries
    # both distributions, what we rewrite and what we decline.
    return (
        RewriteResult(
            command=f"repowise distill --source {source} {wrapped}",
            permission=permission,
            reason=(
                f"repowise distill: compact {family} rendering; full output stays "
                f"recoverable via `repowise expand <ref>`"
            ),
        ),
        family,
        repo_root,
    )


def _select_adapter(argv: list[str]):
    """Pick the adapter from ``--agent <name>`` argv; Claude Code by default.

    Each agent's hook config registers its own flavor (Codex hooks run
    ``repowise-rewrite --agent codex``) — the payloads are near-identical
    JSON, so argv is the only reliable discriminator.

    Resolution goes through the shared registry rather than a name test here.
    This used to be its own ``if agent == "codex"`` ladder, which meant adding
    a harness was a registration *and* an edit in this file — the thing the
    registry exists to stop.
    """
    from repowise.cli.agent_adapters import adapter_for

    agent = ""
    for i, arg in enumerate(argv):
        if arg == "--agent" and i + 1 < len(argv):
            agent = argv[i + 1]
        elif arg.startswith("--agent="):
            agent = arg.split("=", 1)[1]
    return adapter_for(agent)


def main() -> None:
    try:
        adapter = _select_adapter(sys.argv[1:])
        request = adapter.parse_hook_payload(sys.stdin.read())
        if request is not None:
            source = adapter.savings_source
            result, reason, repo_root = _decide(
                request.command,
                request.cwd,
                request.shell,
                source=source,
                session_id=request.session_id,
            )
            outcome = BAILED
            # An agent that can't honor the decided posture gets a
            # passthrough, never a silently escalated rewrite (Codex has no
            # ask-with-mutation — only families set to `allow` rewrite).
            if result is not None:
                if result.permission in adapter.rewrite_permissions:
                    sys.stdout.write(adapter.render_response(result))
                    sys.stdout.flush()
                    outcome = REWRITTEN
                else:
                    reason = BAIL_PERMISSION
            if outcome == REWRITTEN and repo_root and reason in _REPEAT_RAW_FAMILIES:
                _remember_rewrite(repo_root, request.session_id, request.cwd, request.command)
            _count_decision(repo_root, request.session_id, outcome, reason)
    except (SystemExit, KeyboardInterrupt):
        raise
    except BaseException:
        # A hook failure must never surface in the agent transcript.
        pass
    sys.exit(0)


def _count_decision(repo_root: str | None, session_id: str, outcome: str, reason: str) -> None:
    """Record what this invocation decided. After stdout, and never fatal.

    Deferred past the response for the reason every ledger write here is: the
    agent must not wait on accounting. Skipped entirely outside a repowise repo
    — there is no sidecar to write to — and skipped when the harness offered no
    session id, because a row nothing can be attributed to is not worth the
    write.

    This is the only instrument this hook has. A rewrite leaves no trace in a
    transcript, and neither does a passthrough, so without these counters the
    busiest surface in the system reports nothing at all.
    """
    if not repo_root or not session_id:
        return
    try:
        from repowise.cli.hook_ledger import record_rewrite

        record_rewrite(repo_root, session_id, outcome=outcome, reason=reason)
    except Exception:
        return


if __name__ == "__main__":
    main()
