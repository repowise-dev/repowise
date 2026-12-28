"""AgentAdapter interface and the agent-agnostic rewrite request/result types.

Deliberately frugal imports: no ``dataclasses`` (pulls ``inspect``), no
``pathlib`` — this module sits on the PreToolUse hot path where every
millisecond of interpreter startup counts. The request/result types are
plain ``__slots__`` classes for the same reason.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, ClassVar

if TYPE_CHECKING:
    from pathlib import Path

#: The shell dialects a :class:`RewriteRequest` can name. Constants rather
#: than literals because the value is load-bearing twice over, across two
#: processes: the rewrite hook decides which bailouts apply from it, and the
#: ``repowise distill`` it writes decides which interpreter actually executes
#: the command from it. A misspelling would not fail loudly -- it
#: would read as "not powershell" and run the command in the wrong shell.
SHELL_POSIX = "posix"
SHELL_POWERSHELL = "powershell"

#: Savings-ledger ``--source`` labels the rewrite hook derives from the shell
#: dialect, rather than taking from an adapter's ``savings_source``.
#:
#: These two and the two dialects above are one vocabulary with two spellings,
#: and the pair of functions below is the only place they are tied together.
#: That matters more than it looks: ``_decide`` writes the label from the
#: dialect and ``repowise distill`` reads the dialect back out of the label to
#: choose an interpreter, so a rename that touched only one side would not
#: fail — it would run a command in the wrong shell and report success.
HOOK_SOURCE_POSIX = "hook-bash"
HOOK_SOURCE_POWERSHELL = "hook-powershell"


def hook_source_for(shell: str) -> str:
    """The ledger label for a command the hook rewrote in *shell*."""
    return HOOK_SOURCE_POWERSHELL if shell == SHELL_POWERSHELL else HOOK_SOURCE_POSIX


def dialect_for_hook_source(source: str) -> str | None:
    """The dialect *source* names, or None when it names none.

    The inverse of :func:`hook_source_for`, and deliberately narrow. An
    adapter that sets its own ``savings_source`` is absent on purpose:
    ``hook-codex`` says nothing about a dialect, because Codex picks one from
    the host (``codex.py``), and it needs no answer here either way — on
    Windows it reports PowerShell, and everywhere else the host shell is
    already POSIX. None means "no opinion", which every caller reads as the
    host default, so an unknown label can never select an interpreter.
    """
    if source == HOOK_SOURCE_POSIX:
        return SHELL_POSIX
    if source == HOOK_SOURCE_POWERSHELL:
        return SHELL_POWERSHELL
    return None


class RewriteRequest:
    """Agent-agnostic view of one shell command an agent is about to run."""

    __slots__ = ("command", "cwd", "permission_mode", "session_id", "shell")

    def __init__(
        self,
        command: str,
        cwd: str,
        shell: str = "posix",
        session_id: str = "",
        permission_mode: str = "",
    ) -> None:
        self.command = command
        self.cwd = cwd
        #: The agent's permission mode as its payload names it (Claude Code:
        #: ``default``, ``plan``, ``acceptEdits``, ``auto``, ``dontAsk``,
        #: ``bypassPermissions``). Empty when the harness does not send one,
        #: which reads as a mode that prompts.
        self.permission_mode = permission_mode
        #: The agent's session id, carried solely so the rewrite hook can
        #: count itself in the ledger. Empty means "not offered by this
        #: harness", and an unattributable count is not written at all.
        self.session_id = session_id
        #: ``"posix"`` or ``"powershell"`` — which shell dialect the agent
        #: will run the command under. PowerShell commands get extra
        #: classifier bailouts (PS aliases like ``ls`` don't survive a
        #: subprocess wrap through the system shell).
        self.shell = shell


class RewriteResult:
    """A decision to rewrite the command before the agent executes it."""

    __slots__ = ("command", "permission", "reason")

    def __init__(self, command: str, permission: str, reason: str) -> None:
        #: The replacement command (e.g. ``repowise distill pytest -x``).
        self.command = command
        #: ``"ask"`` surfaces the rewritten command for user approval;
        #: ``"allow"`` executes it without a prompt, which only a read-only
        #: command can get (see ``rewrite_hook.auto_approvable``).
        self.permission = permission
        #: One-line human explanation shown in the agent's permission UI.
        self.reason = reason


class RewriteHookStatus:
    """What an installed rewrite hook will actually do.

    ``installed`` keys on the hook *command*, which is what makes an entry
    ours. ``unmatched`` answers the separate question the command cannot: of
    the tool names this agent runs commands with, which does the entry's
    matcher fail to select? An entry left behind by an upstream tool rename is
    registered and fires on some or none of them, and all three states read as
    "installed" until they are reported apart.
    """

    __slots__ = ("fires", "installed", "matcher", "unmatched")

    def __init__(
        self,
        installed: bool,
        matcher: str | None,
        unmatched: tuple[str, ...] = (),
        fires: bool = False,
    ) -> None:
        self.installed = installed
        #: The matcher as written in the agent's config; ``""`` when the entry
        #: carries none, which every agent here reads as match-all.
        self.matcher = matcher
        #: Shell tool names, sorted, that this matcher provably does not
        #: select. Empty when it selects all of them *and* when there is
        #: nothing to check against — an unknowable case must not read as a
        #: broken hook, because claiming a working hook is dead is the worse
        #: error of the two.
        self.unmatched = unmatched
        #: True unless the matcher selects *none* of them, which is a hook
        #: that runs for nothing at all. A matcher that selects some but not
        #: all still fires, and still misses ``unmatched``. Derived when
        #: nothing is unmatched, so a caller cannot accidentally construct an
        #: installed hook that misses nothing and claims not to fire.
        self.fires = fires or (installed and not unmatched)


#: Characters that keep a matcher in the plain-list dialect. Anything outside
#: this set makes the agent read the matcher as a regular expression.
_PLAIN_MATCHER_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_- ,|"
)


def unmatched_tool_names(matcher: str | None, names: frozenset[str]) -> tuple[str, ...]:
    """Which of *names* the matcher does not select, sorted.

    Two dialects, and getting the split wrong is the one failure that matters
    here — reporting a working hook dead is worse than missing a dead one, so
    every uncertain case resolves to "selected".

    A matcher of letters, digits, ``_``, ``-``, spaces, commas and ``|`` is a
    plain list of tool names, matched exactly. Anything else is a regular
    expression, and an **unanchored** one: ``Shell$`` selects ``PowerShell``.
    Anchoring it here would call that matcher inert while the agent happily
    fires on it. A pattern that will not compile falls back to the list
    reading. An absent matcher is match-all, and an agent that declares no
    tool names is no evidence at all; both answer with nothing missing.
    """
    import re

    if not matcher or not names:
        return ()
    if set(matcher) <= _PLAIN_MATCHER_CHARS:
        listed = {part.strip() for part in matcher.replace(",", "|").split("|")}
        return tuple(sorted(n for n in names if n not in listed))
    try:
        pattern = re.compile(matcher)
    except re.error:
        return tuple(sorted(n for n in names if n != matcher.strip()))
    return tuple(sorted(n for n in names if not pattern.search(n)))


class AgentAdapter(ABC):
    """Everything agent-specific about repowise's hooks, in one declaration.

    Implementations translate between one agent's hook protocol and the
    agent-agnostic :class:`RewriteRequest`/:class:`RewriteResult` pair, own
    that agent's hook install/uninstall, and **answer the capability questions
    the hook surfaces would otherwise ask about a client by name**. The
    classification logic in :mod:`repowise.cli.rewrite_hook` and the
    PostToolUse surfaces in :mod:`repowise.cli.commands.augment_cmd` never see
    a hook payload and never branch on ``client == "codex"``.

    That last part is why the capability class variables below exist. There
    are now three surfaces that replace a tool result, and each one asking
    "which client is this, and can it honour ``updatedToolOutput``?" for
    itself is three copies of an answer that belongs to the adapter. Adding a
    fourth harness should be one registration here, not a new branch in three
    modules.
    """

    #: Stable adapter identifier (e.g. ``"claude-code"``).
    name: ClassVar[str]

    #: Savings-ledger ``source`` tag for commands this agent's rewrite hook
    #: wrapped, so ``repowise saved --by source`` can tell harnesses apart.
    #: None means "derive it from the shell dialect", which is what the
    #: original harness does (``hook-bash`` / ``hook-powershell``). Declared
    #: here rather than tested for by name at the call site.
    savings_source: ClassVar[str | None] = None

    #: Permission postures this agent's hook protocol can actually honor for
    #: a rewritten command. Claude Code supports ask-with-mutation; an agent
    #: that can only allow-with-mutation (Codex) narrows this to
    #: ``{"allow"}`` and the hook passes ``ask`` decisions through untouched
    #: rather than silently escalating them to an unprompted rewrite.
    rewrite_permissions: ClassVar[frozenset[str]] = frozenset({"ask", "allow"})

    #: Whether this agent's PostToolUse protocol has a field that *replaces*
    #: a tool result at all. Codex's carries a context string and nothing
    #: else, so a replacement handed to it is dropped on the floor, and
    #: dropped **silently**, which is how a surface can record served rows
    #: while every agent still sees the original bytes. Default False: a
    #: harness is assumed unable to replace until its adapter says otherwise,
    #: because the cost of assuming wrong is a ledger full of savings that
    #: never happened.
    replaces_tool_output: ClassVar[bool] = False

    #: Tool names this agent uses to run a shell command. The installed hook's
    #: matcher is derived from this set and checked back against it, so an
    #: upstream rename cannot leave a matcher and a gate disagreeing in
    #: silence. Empty means the adapter declines to say.
    shell_tool_names: ClassVar[frozenset[str]] = frozenset()

    #: Tool names that read a file, edit one, and search the tree. The
    #: PostToolUse dispatcher routes on these rather than on literals, so a
    #: harness that calls its editor ``apply_patch`` needs no branch of its
    #: own. Empty means this agent has no such tool, which is a real answer
    #: and not an omission: an agent that reaches the shell to search has no
    #: search tool to register a matcher against, and registering one anyway
    #: buys a surface that can never fire.
    read_tool_names: ClassVar[frozenset[str]] = frozenset()
    edit_tool_names: ClassVar[frozenset[str]] = frozenset()
    search_tool_names: ClassVar[frozenset[str]] = frozenset()

    def supports_updated_output(self) -> bool:
        """Whether the *installed build* of this agent can honour a replacement.

        Separate from :attr:`replaces_tool_output`, which is about the
        protocol: an agent whose protocol has the field may still be running a
        release that predates it. Only an adapter that answers True to both is
        handed a replacement. Default False, matching the class default above.
        """
        return False

    @abstractmethod
    def detect(self) -> bool:
        """True when this agent appears to be installed for the current user."""

    @abstractmethod
    def parse_hook_payload(self, raw: str) -> RewriteRequest | None:
        """Parse the agent's hook stdin into a request, or None to pass through.

        Must never raise on malformed input — a broken payload is a
        passthrough, not an error.
        """

    @abstractmethod
    def render_response(self, result: RewriteResult) -> str:
        """Render *result* as the agent's hook stdout protocol."""

    @abstractmethod
    def install_rewrite_hook(self) -> Path | None:
        """Register the rewrite hook with this agent; returns the config path."""

    @abstractmethod
    def uninstall_rewrite_hook(self) -> bool:
        """Remove the rewrite hook; True when something was removed."""

    @abstractmethod
    def rewrite_hook_installed(self) -> bool:
        """True when the rewrite hook is currently registered."""

    def rewrite_hook_matcher(self) -> str | None:
        """The installed entry's tool matcher, or None when not installed.

        ``""`` means the entry carries no matcher. An adapter that cannot
        report one leaves this at None and gets the presence answer, which is
        what this method refines and is never worse than.
        """
        return None

    def rewrite_hook_status(self) -> RewriteHookStatus:
        """Whether the rewrite hook is registered *and* still points at a tool.

        One config read, not two: an adapter that can report a matcher answers
        presence with the same lookup, so the two can never disagree about a
        file being rewritten underneath them. Only an adapter that cannot
        report one falls back to the separate presence check.
        """
        matcher = self.rewrite_hook_matcher()
        if matcher is None:
            if not self.rewrite_hook_installed():
                return RewriteHookStatus(False, None)
            matcher = ""  # installed, but this adapter cannot say on what
        unmatched = unmatched_tool_names(matcher, self.shell_tool_names)
        fires = not self.shell_tool_names or len(unmatched) < len(self.shell_tool_names)
        return RewriteHookStatus(True, matcher, unmatched, fires)
