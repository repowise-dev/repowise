"""What the rewrite hook may approve depends on what the shell makes of each word.

Decisions only: nothing here is ever run.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from repowise.cli import claude_rules, rewrite_hook, shell_words
from repowise.cli.agent_adapters.base import SHELL_POWERSHELL

BASH_NEVER = [
    # code of its own
    'git log "$(id)"',
    'git log "`id`"',
    "git log $(id)",
    "git log <(id)",
    'git log "${x@P}"',
    'echo "$(id)" && git log',
    "git log && echo `id`",
    'cd "$(id)" && ls',
    "git log\nid",
    # variables and quoting that says more than it shows
    "git log $X",
    'cat "$HOME/x.log"',
    "tail $HOME/x",
    "git log -- $'x'",
    "git log # x",
    # parentheses
    "git log (id)",
    "grep x !(a)",
    "grep x @(a|b)",
    # braces that name another path or a flag
    "grep -rn x {/etc,src}",
    "grep x {../..,src}",
    "grep x {src,~}",
    "grep x src{,/../..}/y",
    "ls {a,{b,/etc}}",
    "ls {.../}etc",
    "git diff {--output=x,src}",
    "cd {/etc,src} && ls",
    # globs that can climb or name a flag
    "cat [/]etc/x.log",
    "grep x .*",
    "grep x .?/x",
    "grep x .[.]/x",
    "grep x -*",
    "ls ***/x",
    # paths behind quotes, escapes, a tilde or a flag
    'grep x "."."/other"',
    r"grep x .\./other",
    'rg x "a"/../..',
    "ls ~",
    "grep x --file=~/x",
    "grep x if=~/x",
    "ls =ls",
    "grep -nf../x y",
    "grep -nf/etc/x y",
    # a flag that writes or runs something, in pieces or cut short
    'git diff --out"put=x"',
    "git grep --open=vim x",
    "rg --hostname-bin x y",
    'fd x "-x" id',
    "fd -Hx id",
    "fd x --exec=id",
    "git log | rg --pre=./x y README.md",
    "printf -v PATH . && git log",
    "printf -vPATH . && git log",
    "kubectl logs p --kubeconfig=x.yaml",
    "journalctl --cursor-file=README.md",
    "tree -R -L 1 -H .",
    "find -files0-from README.md",
    # a search or listing that follows links
    "grep -R x src",
    "grep -nR x src",
    "egrep -R x src",
    "ls -RL src",
    'grep -"R" x src',
    r"grep \-R x src",
    "grep --deref x src",
    "git log | grep -R x src",
    "find -L src -name x",
    "find src -follow -name x",
    "rg -nL x src",
    "rg --follow x src",
    "fd -HL x",
    "tree -al src",
    # a `cd` that may go to more than one folder
    "git log && cd s* && grep x key",
    "git log && cd sr[c] && grep x key",
    "git log && cd s{rc,ub} && grep x key",
    "git log && cd src{,} && grep x key",
    "git log && cd +1 && grep x key",
    "git log && cd - && grep x key",
    "git log && cd src sub && grep x key",
    "git log && cd -P src && grep x key",
    "fd x --base-directory=src key",
    "fd -C src x key",
    # a word that is a flag to one tool and a path to another
    "rg -f=/etc/x y",
    "rg -nf=../x y",
    "grep x -a/../../y",
    "grep x -- --a/../../y",
    # a tool name with quotes, an escape or a suffix
    '"ls;id"',
    '"ls>README.md"',
    'ls";id"',
    r"ls\;id",
    "'ls|id'",
    "rg.exe --pre=id x",
    "find.exe . -delete",
    # tsc told to write after all
    "tsc --noEmit --noEmit false",
    "tsc --noEmit -noEmit false",
    "tsc --noEmit null",
    "tsc --noEmit -init",
    "tsc --noEmit --incremental --tsBuildInfoFile README.md",
    "tsc --noEmit @args.txt",
]

BASH_STILL = [
    "git status",
    "git log --oneline -5 | head -3",
    'git log --format="%h %s"',
    "git log --format='%h|%an'",
    'git log --grep="fix: it\'s"',
    "git log 2>/dev/null",
    "git show HEAD@{1}",
    "git show stash@{0}",
    "git show HEAD^{tree}",
    "git show HEAD~2:src/a.py",
    "git diff main...HEAD",
    "git diff main..HEAD -- src",
    'git diff -- "src/a b.py"',
    "cd src && git log",
    "grep -rn x src/**/*.py",
    "grep -rn x --include=*.{ts,tsx} src",
    "ls *.md",
    "ls *.{md,txt}",
    'grep -n "foo.*bar" src/a.py',
    'grep -rn "a|b" src',
    "grep -rn 'def foo(' src",
    'grep -rn "x$" src',
    r'grep -rn "^x$\|y" src',
    "fd -e py x",
    "grep -rnil x src",
    "tree -L 2 src",
    "find src -maxdepth 2 -ls",
    r"grep -rnE ':\s*(//|\*|/\*)' src",
    "tsc --noEmit -p tsconfig.json",
    "git log | rg x",
    "printf x && git log",
    'grep -rn "[[:space:]]x" src',
    r"grep -rnE '^(def|class) \w+' src",
    "grep -rn \u00e9 src",
    'rg "[^a-z]foo" src',
    "rg -n 'a{2,3}' src",
    "rg -g '!src/**' x",
    'find . -name "*.py" ! -path "./x/*"',
    "sed -n 1,5p src/a.py && git log",
    "git log && cd 'src/sub' && grep -rn x .",
    "git log && cd src && cd sub && ls",
    "rg -tpy -A3 x src",
]

POWERSHELL_NEVER = [
    "git log (id)",
    "git log @(id)",
    "git log @{a=1}",
    "git log @splat",
    "git log {id}",
    "git log --format=(id)",
    "git log src(id)",
    "rg x (Get-Content y)",
    'git log "$(id)"',
    'git log "$x"',
    "git log $x",
    "git log `x",
    "git log a,b",
    "git log --% %X%",
    "git log #x",
    # a backslash ends no quoted run here, and a curly quote does
    r'rg "x\" (id) "z"',
    'rg "a\u201d (id) \u201cb" src',
    "git log \u201c$x\u201d",
    # Windows PowerShell passes an inner quote and a last backslash on as they are
    "rg 'a\" --pre=x \"' src",
    r"rg x 'C:\'",
    r"rg x C:\Users",
    r"rg x ..\other",
    "git log -n../x",
    "'ls;id'",
    "rg.exe --pre=id x",
    "tsc --noEmit '' false",
]

POWERSHELL_STILL = [
    "git status",
    "git log --oneline -5",
    "git log --format='%h %s'",
    'git log --format="%h %s"',
    "git diff HEAD~1 -- src/a.py",
    "git diff main...HEAD",
    "git show HEAD:src/a.py",
    'rg "foo.*bar" src',
    r"rg -n foo src\sub",
    "rg 'def foo' src",
]


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    root = tmp_path / "repo"
    (home / ".claude").mkdir(parents=True)
    (root / ".repowise").mkdir(parents=True)
    (root / "src" / "sub").mkdir(parents=True)
    for name in ("README.md", "src/a.py", "src/sub/b.py"):
        (root / name).write_text("x", encoding="utf-8")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.setattr(rewrite_hook, "_distill_on_path", lambda: True)
    return root


def _permission(command: str, repo: Path, shell: str = "posix", mode: str = "default"):
    result = rewrite_hook.decide(command, str(repo), shell, permission_mode=mode)
    return result.permission if result else None


@pytest.mark.parametrize("command", BASH_NEVER)
def test_bash_is_not_approved(repo, command) -> None:
    assert _permission(command, repo) != "allow"
    assert _permission(command, repo, mode="auto") is None


@pytest.mark.parametrize("command", BASH_STILL)
def test_ordinary_bash_is_still_approved(repo, command) -> None:
    assert _permission(command, repo) == "allow"


@pytest.mark.parametrize("command", POWERSHELL_NEVER)
def test_powershell_is_not_approved(repo, command) -> None:
    assert _permission(command, repo, SHELL_POWERSHELL) != "allow"
    assert _permission(command, repo, SHELL_POWERSHELL, "auto") is None


@pytest.mark.parametrize("command", POWERSHELL_STILL)
def test_ordinary_powershell_is_still_approved(repo, command) -> None:
    assert _permission(command, repo, SHELL_POWERSHELL) == "allow"


def test_a_glob_that_matches_a_link_is_not_approved(repo, tmp_path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    _link(repo / "src" / "link", outside)
    for command in ("grep x src/l*/key", "grep x src/*", "grep x src/**/key", "grep x s*/li?k/key", "grep x s*/link/key", "grep x s*/link", "grep x **/link/key"):
        assert _permission(command, repo) == "ask"
    assert _permission("grep x src/a*", repo) == "allow"


def _link(link: Path, target: Path) -> None:
    """A link to the folder *target*; on Windows a junction, which needs no privileges."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_a_glob_in_cd_does_not_hide_a_link_below_it(repo, tmp_path) -> None:
    (tmp_path / "outside").mkdir()
    _link(repo / "src" / "key", tmp_path / "outside")
    for command in (
        "git log && cd s* && grep x key",
        "git log && cd src && grep x key",
        "git log && cd src/s*/.. && grep x key",
    ):
        assert _permission(command, repo) == "ask"
    assert _permission("git log && cd src && grep x a.py", repo) == "allow"


def test_a_cd_to_a_link_is_followed(repo, tmp_path) -> None:
    (tmp_path / "outside").mkdir()
    _link(repo / "out", tmp_path / "outside")
    _link(repo / "in", repo / "src")
    assert _permission("git log && cd out && grep x key", repo) == "ask"
    assert _permission("git log && cd in && grep x a.py", repo) == "allow"


def test_a_plain_cd_asks_when_cdpath_is_set(repo, monkeypatch) -> None:
    monkeypatch.setenv("CDPATH", str(repo.parent))
    assert _permission("git log && cd src && grep x a.py", repo) == "ask"
    assert _permission("git log && cd ./src && grep x a.py", repo) == "allow"


@pytest.mark.parametrize(
    ("name", "command"),
    [
        ("-fsecret", "git log && grep x -fsecret"),
        ("-fsecret", "grep x -- -fsecret"),
        ("--file=secret", "grep x --file=secret"),
        ("--file=secret", "grep x -- --file=secret"),
        ("secret", "rg -f=secret x"),
        ("secret", "grep -nfsecret x"),
        ("secret", "grep --file=secret x"),
    ],
)
def test_a_word_like_a_flag_is_also_judged_as_a_path(repo, tmp_path, name, command) -> None:
    assert _permission(command, repo) == "allow"
    (tmp_path / "outside").mkdir()
    _link(repo / name, tmp_path / "outside")
    assert _permission(command, repo) == "ask"


def test_a_link_is_seen_after_a_cd_that_may_not_happen(repo, tmp_path) -> None:
    outside = tmp_path / "outside"
    outside.write_text("x", encoding="utf-8")
    try:
        (repo / "evil").symlink_to(outside)
    except OSError:
        pytest.skip("no right to make a symlink here")
    for command in (
        "cd nope; grep x evil",
        "true && cd src; grep x evil",
        "grep -nfevil README.md",
    ):
        assert _permission(command, repo) == "ask"


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe runs the wrapped command only there")
def test_what_cmd_would_change_is_not_approved(repo, monkeypatch) -> None:
    monkeypatch.setenv("REPOWISE_T", "a b")
    for command in ("rg 'x%REPOWISE_T:~1,1%--pre=id' src", "rg '%repowise_t%' src", "rg '%CD%' src"):
        assert _permission(command, repo, SHELL_POWERSHELL) != "allow"
    assert _permission("rg foo src", repo, SHELL_POWERSHELL) == "allow"
    (repo / "rg.bat").write_text("", encoding="utf-8")
    assert _permission("rg foo src", repo, SHELL_POWERSHELL) == "ask"


def test_a_prefix_rule_does_not_approve_a_second_command_in_the_name(repo, monkeypatch) -> None:
    rules = {"deny": [], "ask": [], "allow": ["Bash(ls:*)", "Bash(ls*)"]}
    monkeypatch.setattr(claude_rules, "_collect_rules", lambda *_: rules)
    assert _permission("ls src", repo) == "allow"
    for command in ('ls";id"', '"ls;id"', "'ls;id' 2>&1"):
        assert _permission(command, repo) is None


def test_a_glob_that_matches_a_name_like_a_flag_is_not_approved(repo) -> None:
    (repo / "-R").write_text("x", encoding="utf-8")
    assert _permission("grep x *", repo) == "ask"
    assert _permission("grep x src/*", repo) == "allow"


def test_fixed_parts_of_a_glob_keep_their_case(repo, monkeypatch) -> None:
    listed, entries = [], shell_words._entries
    monkeypatch.setattr(shell_words, "_entries", lambda f: (listed.append(f), entries(f))[1])
    (repo / "Upper" / "Inner").mkdir(parents=True)
    # The part that matches ignores case, as a shell may.
    assert _permission("grep x Upper/i*/Name*", repo) == "allow"
    assert listed and all("Upper" in folder for folder in listed)
    assert any(folder.endswith("Inner") for folder in listed)


def test_a_glob_below_a_folder_that_is_not_there_stays_text(repo) -> None:
    assert _permission("grep x nowhere/*.py", repo) == "allow"
    assert _permission("grep x README.md/*", repo) == "allow"


def test_a_folder_that_cannot_be_listed_is_not_approved(repo, monkeypatch) -> None:
    def refuse(_folder):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(shell_words.os, "scandir", refuse)
    assert _permission("grep x src/*", repo) == "ask"


def test_a_folder_too_big_to_look_through_is_not_approved(repo, monkeypatch) -> None:
    monkeypatch.setattr(shell_words, "_MAX_GLOB_ENTRIES", 1)
    assert _permission("grep x src/*", repo) == "ask"


@pytest.mark.skipif(os.name != "nt", reason="only Unix tools on Windows do this")
def test_quoted_text_a_unix_tool_expands_again_is_not_approved(repo) -> None:
    for command in ("grep x '{/etc,src}'", "grep x \"''/etc/x\"", "tail '.*'"):
        assert _permission(command, repo) == "ask"
    assert _permission("grep x '{/etc, src}'", repo) == "allow"


@pytest.mark.parametrize(
    ("command", "shell"),
    [('git log "$(id)"', "posix"), ("git log (id)", SHELL_POWERSHELL)],
)
def test_a_prefix_rule_does_not_approve_code_inside_a_word(
    repo, monkeypatch, command, shell
) -> None:
    rules = {"deny": [], "ask": [], "allow": ["Bash(git log:*)", "PowerShell(git log:*)"]}
    monkeypatch.setattr(claude_rules, "_collect_rules", lambda *_: rules)
    assert _permission("git log -5", repo, shell) == "allow"
    assert _permission(command, repo, shell) is None
    # Nothing prompts there, and the original would have run as it is.
    assert _permission(command, repo, shell, "bypassPermissions") == "allow"


@pytest.mark.parametrize("rule", ["{}(pytest:*)", "{}", "{}(*)"])
@pytest.mark.parametrize(
    ("shell", "tool", "other"),
    [("posix", "Bash", "PowerShell"), (SHELL_POWERSHELL, "PowerShell", "Bash")],
)
def test_an_allow_rule_counts_for_its_own_tool_only(
    repo, monkeypatch, shell, tool, other, rule
) -> None:
    rules = {"deny": [], "ask": [], "allow": [rule.format(other)]}
    monkeypatch.setattr(claude_rules, "_collect_rules", lambda *_: rules)
    assert _permission("pytest -x", repo, shell) == "ask"
    if shell == "posix":
        assert _permission("pytest -x && git status", repo) == "ask"
    rules["allow"] = [rule.format(tool)]
    assert _permission("pytest -x", repo, shell) == "allow"
    # Deny and ask rules count for both tools.
    rules["deny"] = [rule.format(other)]
    assert _permission("pytest -x", repo, shell) is None


@pytest.mark.parametrize("agent", ["codex", "cursor"])
def test_other_agents_get_the_same_answer(repo, agent) -> None:
    adapter = rewrite_hook._select_adapter(["--agent", agent])
    tool = sorted(adapter.shell_tool_names)[0]
    payload = (
        '{"hook_event_name": "%s", "tool_name": "%s", "cwd": %s, "tool_input": {"command": "%s"}}'
    )
    event = "preToolUse" if agent == "cursor" else "PreToolUse"
    cwd = '"' + str(repo).replace("\\", "/") + '"'
    request = adapter.parse_hook_payload(payload % (event, tool, cwd, "git log (id)"))
    assert request is not None
    result = rewrite_hook.decide(request.command, request.cwd, request.shell)
    assert result is None or result.permission not in adapter.rewrite_permissions
