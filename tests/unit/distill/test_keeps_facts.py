"""What a distilled output may never lose: another command's lines, the reason
for a failure, and the matches of a search."""

from __future__ import annotations

import re
import time

import pytest

from repowise.core.distill import distill_output
from repowise.core.distill.filters.base import is_error_line, is_failure_line, strip_ansi
from repowise.core.distill.registry import filter_registry
from repowise.core.distill.router import runs_several_commands

# -- chains --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "several"),
    [
        ("git status && git log -5", True),
        ("git status; ls", True),
        ("pytest || cat log.txt", True),
        ("git status\nls -la", True),
        ("server & curl localhost", True),
        ("for f in a b; do cat $f; done", True),
        ('bash -c "git status && ls"', True),
        ("ssh host 'git log; ls'", True),
        ("(cd web && npm test) && ls", True),
        ("git log -60 HEAD^; cat notes.txt", True),
        ("git log HEAD^\ncat notes.txt", True),
        ('dir "C:\\a\\" & type "b.txt"', True),
        ("npm run build # don't\n./deploy # it's done", True),
        ("export && ls -la", True),
        ("set; git status", True),
        ("cd - && git status", True),
        ("set -e; git status", False),
        ('fish -c "a; b"', True),
        ("git log -5", False),
        ("cd web && npm test", False),
        ('cd "my dir"; export CI=1; FOO=2; npm test', False),
        ("source .venv/bin/activate && pytest", False),
        ("pytest -q 2>&1 | tail -50", False),
        ("make &> out.txt", False),
        ("npm run build || true", False),
        ("pytest;", False),
        ("sleep 1 & pytest", False),
        ('grep -rn "a && b; c" src', False),
        ("git log --format='%h; %s'", False),
        (r"find . -name x -exec grep y {} \;", False),
        ("pytest \\\n  -x", False),
        ('python -c ^"import sys; print(1)^"', False),
        ("", False),
    ],
)
def test_runs_several_commands(command: str, several: bool) -> None:
    assert runs_several_commands(command) is several


def _log(n: int, sha: str = "a1b2c3d") -> str:
    return "\n".join(
        f"commit {sha}{i:04x}\nAuthor: Ann <a@b.c>\nDate:   Thu Jun 5 10:12:01 2026 +0530\n\n"
        f"    fix: change {i}\n    \n    body of {i}, long enough to be worth folding away\n"
        for i in range(n)
    )


_STATUS = (
    "On branch main\nYour branch is ahead of 'origin/main' by 2 commits.\n"
    '  (use "git push" to publish your local commits)\n\n'
    "Changes not staged for commit:\n"
    '  (use "git add <file>..." to update what will be committed)\n'
    '  (use "git restore <file>..." to discard changes in working directory)\n'
    + "".join(f"\tmodified:   src/m{i}.py\n" for i in range(20))
    + '\nno changes added to commit (use "git add" and/or "git commit -a")'
)
_DIFF = "\n".join(
    f"diff --git a/src/m{i}.py b/src/m{i}.py\nindex 1111111..2222222 100644\n"
    f"--- a/src/m{i}.py\n+++ b/src/m{i}.py\n@@ -1,21 +1,21 @@\n"
    + "".join(f"     context line {j}\n" for j in range(20))
    + f"-old {i}\n+new {i}"
    for i in range(15)
)
_STAT = (
    "\n".join(f" src/pkg/stat_{i}.py | {i + 1} {'+' * (i % 9 + 1)}" for i in range(90))
    + "\n 90 files changed, 4095 insertions(+)"
)
_LS = "total 48\n" + "\n".join(
    f"-rw-r--r-- 1 ann staff {100 + i} Dec 27 10:12 listed_{i}.py" for i in range(60)
)
_GREP = "\n".join(
    f"packages/core/src/some/long/path.py:{i}:    call(target, {i})" for i in range(60)
)
_PYTEST = (
    "============================= test session starts =============================\n"
    + "\n".join(f"tests/test_a.py::test_{i} PASSED   [ {i}%]" for i in range(60))
    + "\n============================= 60 passed in 1.20s =============================="
)
_OWN = {
    "git status": _STATUS,
    "git log": _log(18),
    "git diff": _DIFF,
    "git diff --stat HEAD~9": _STAT,
    "ls -la": _LS,
    "grep -rn call packages": _GREP,
    "pytest -v": _PYTEST,
}
_FOREIGN = {
    "text": "BUILD_ID=8841\nERROR: lock file is stale\nrelease/0.66 (dirty)\n  (a note)",
    "python": "    indented = 1\n    return indented\n\ndef f():\n    pass",
    "makefile": "\ttab: one\n\tpython -m build\nall:\n\techo ok",
    "table": " name | 3\n other | 12 ++\nrows follow",
    "paths": "src/only_here.py\nsrc/and_here.py",
    "short log": "a1b2c3d fix: one\nb2c3d4e feat: two",
    "matches": "src/elsewhere.py:3:hit\nsrc/elsewhere.py:9:hit",
    "status": "On branch release\nnothing to commit, working tree clean",
}


@pytest.mark.parametrize("foreign", _FOREIGN)
@pytest.mark.parametrize("own", _OWN)
@pytest.mark.parametrize("own_first", [True, False])
def test_a_chain_keeps_every_line_of_the_other_command(
    store, own: str, foreign: str, own_first: bool
) -> None:
    theirs = _FOREIGN[foreign]
    parts = [(own, _OWN[own]), ("./other", theirs)]
    if not own_first:
        parts.reverse()
    raw = "\n".join(text for _, text in parts)
    result = distill_output(raw, command=" && ".join(c for c, _ in parts), store=store)
    for line in filter(str.strip, theirs.splitlines()):
        # A match may move under its file's heading, a listed name under its folder.
        for word in re.split(r"[:/\s]+", line.strip()):
            assert word in result.text, f"{line!r} vanished"
    assert len(result.text) <= len(raw)
    if result.distilled:
        assert store.get(result.ref) == raw


@pytest.mark.parametrize("own", ["git status", "git log", "git diff --stat HEAD~9", "ls -la"])
def test_a_chain_still_folds_the_part_that_is_certain(store, own: str) -> None:
    raw = _OWN[own] + "\nBUILD_ID=8841"
    result = distill_output(raw, command=f"{own}; ./other", store=store)
    assert result.distilled
    assert "BUILD_ID=8841" in result.text


@pytest.mark.parametrize(
    ("command", "first", "second"),
    [
        ("git log -30; git log --all -3", _log(30), _log(3, "ffff999")),
        (
            "find a -name x; cat names.txt",
            "\n".join(f"src/d{i}/f.py" for i in range(400)),
            "only-in-names\n",
        ),
        (
            "grep -rn a src; grep -rn b src",
            "\n".join(f"src/a{i % 40}.py:{i}:a" for i in range(1, 400)),
            "src/last.py:7:b",
        ),
        (
            "(cd a && find .); (cd b && find .)",
            "\n".join(f"./src/a{i}.py" for i in range(60)),
            "\n".join(f"./src/b{i}.py" for i in range(60)),
        ),
        # A report cut short by `head`: what follows would read as its rest.
        (
            "git diff | head -300; sed -n 1,9p app.py",
            _DIFF.rsplit("\n", 9)[0],
            "    self.fact = 1\n- item\n",
        ),
        (
            "git log -30 | head -200; sed -n 1,9p app.py",
            _log(15) + "\ncommit abcdef1\nAuthor: Ann <a@b.c>\n",
            "    return SECRET_FACT",
        ),
        (
            "timeout 9 pytest a; cat notes; pytest b",
            _PYTEST.rsplit("\n", 1)[0],
            "NOTE port=8841\n1 passed in 0.1s",
        ),
        ("npm run build && ./deploy", "Compiling a\n" * 80, "deployed as release-77"),
        ("pip install x; python run.py", "Requirement already satisfied: a\n" * 80, "result 42"),
        ("tail -99 a.log; ./report", "2026-12-27 10:00:00 INFO tick 1\n" * 99, "report line"),
    ],
)
def test_a_chain_that_cannot_be_told_apart_stays_raw(
    store, command: str, first: str, second: str
) -> None:
    raw = first + "\n" + second
    result = distill_output(raw, command=command, store=store)
    assert result.text == raw


def test_a_killed_pytest_run_does_not_swallow_what_follows(store) -> None:
    killed = _PYTEST.rsplit("\n", 1)[0]
    raw = f"{killed}\nNOTE port=8841\n{_PYTEST}"
    result = distill_output(raw, command="pytest a; cat notes; pytest b", store=store)
    assert result.distilled
    assert "NOTE port=8841" in result.text


def test_two_searches_naming_the_same_file_stay_apart(store) -> None:
    a, b = (
        "\n".join(f"src/some/long/path/config.py:{i}:{repo}_{i}" for i in range(1, 30))
        for repo in ("first", "second")
    )
    command = "git -C a grep -n _; git -C b grep -n _"
    result = distill_output(f"{a}\n{b}", command=command, store=store)
    assert result.distilled
    first, second = result.text.split("  src/some/long/path/config.py\n")[1:]
    assert "first_29" in first and "second_" not in first
    assert "second_1" in second


def test_a_state_git_status_does_not_render_is_printed(store) -> None:
    raw = _STATUS.replace(
        "Your branch is ahead of 'origin/main' by 2 commits.\n", ""
    ) + "\nYou are currently rebasing branch 'x' on 'y'."
    result = distill_output(raw, command="git status", store=store)
    assert result.distilled
    assert "currently rebasing branch 'x'" in result.text


# -- the reason for a failure --------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "KeyError: 'region'",
        "app.billing.PaymentError: gateway returned 502",
        "java.lang.NullPointerException: x",
        "E       assert 4 == 3",
        '>       return d["region"]',
        "ModuleNotFoundError: No module named 'x'",
    ],
)
def test_error_lines(line: str) -> None:
    assert is_error_line(line)


@pytest.mark.parametrize(
    "line",
    [
        "app.py:5: in load",
        "src/a.ts(3,7): what",
        "  --> src/lib.rs:8:12",
        '  File "app/jobs.py", line 88, in run',
        " ❯ cart.test.ts:3:45",
        "  on main.tf line 12, in resource",
        "e: file:///w/src/Main.kt:12:5 Unresolved reference 'foo'.",
        "e: /w/src/Main.kt: (12, 5): Unresolved reference: foo",
    ],
)
def test_locations_are_failure_lines_but_not_error_lines(line: str) -> None:
    assert is_failure_line(line) and not is_error_line(line)


@pytest.mark.parametrize("line", ["a mirror", "terror", "tests/test_a.py ....", "E", "> build", "e: 0.93"])
def test_ordinary_lines_are_not_failures(line: str) -> None:
    assert not is_failure_line(line)


def test_gradle_keeps_kotlin_errors_and_warnings(store) -> None:
    error = "e: file:///w/src/Main.kt:12:5 Unresolved reference 'foo'."
    warning = "w: file:///w/src/Main.kt:20:9 Variable 'x' is never used."
    tasks = "".join(f"> Task :m{i}:compileKotlin UP-TO-DATE\n" for i in range(60))
    raw = f"{tasks}> Task :app:compileKotlin FAILED\n{error}\n{warning}\n{tasks}BUILD FAILED in 3s\n"
    result = distill_output(raw, command="gradle build", exit_code=1, store=store)
    assert result.distilled
    assert error in result.text
    assert warning in result.text


def test_only_a_lowercase_w_is_a_kotlin_warning() -> None:
    raw = "\n".join(f"line {i}" for i in range(30)) + "\nW: 3 files skipped\n" + "tail\n" * 14
    out = filter_registry.get("build_output").distill(raw, command="gradle build")
    assert "W: 3 files skipped" not in out


def test_quiet_pytest_keeps_the_exception_and_where_it_was_raised(store) -> None:
    block = (
        "________________ test_{0} ________________\n\n    def test_{0}():\n"
        + "        filler = 1\n" * 12
        + '>       load("{0}")\n\ntests/test_app.py:{0}: \n_ _ _ _\n\n'
        + "        more = 2\n" * 12
        + ">       return d[k]\nE       KeyError: 'region{0}'\n\napp.py:5: KeyError\n"
    )
    raw = (
        "....FFF\n=================== FAILURES ===================\n"
        + "".join(block.format(i) for i in range(10, 13))
        + "3 failed, 4 passed in 0.12s\n"
    )
    result = distill_output(raw, command="pytest -q", exit_code=1, store=store)
    assert result.distilled
    for i in range(10, 13):
        assert f"KeyError: 'region{i}'" in result.text
        assert f"tests/test_app.py:{i}:" in result.text
        assert f'load("{i}")' in result.text


def test_a_passing_test_named_after_an_error_is_still_folded() -> None:
    raw = _PYTEST.replace("test_7 PASSED", "test_raises_KeyError PASSED")
    out = filter_registry.get("test_output").distill(raw, command="pytest -v")
    assert "test_raises_KeyError" not in out
    assert "(60 progress lines omitted)" in out


def test_every_jest_failure_is_its_own_block(store) -> None:
    raw = "\n".join(
        [
            "FAIL src/a.test.js",
            *(
                f"  ● suite › case {i}\n\n    expect(received).toBe(expected)\n\n"
                f"    Expected: {i}\n    Received: {i + 1000}\n\n      at x (src/a.test.js:{i}:3)\n"
                for i in range(15)
            ),
            "  ● suite › waits\n\n    Test timed out in 5000 ms.\n    reason after the message",
            *(f"  ✓ throws TypeError number {i} (1 ms)" for i in range(60)),
            "Tests:       16 failed, 60 passed, 76 total",
        ]
    )
    result = distill_output(raw, command="npx jest", exit_code=1, store=store)
    assert result.distilled
    for i in range(15):
        assert f"● suite › case {i}\n" in result.text
        assert f"Expected: {i}\n" in result.text
        assert f"Received: {i + 1000}" in result.text
        assert f"src/a.test.js:{i}:3" in result.text
    assert "reason after the message" in result.text
    assert "✓" not in result.text
    assert "(60 passing tests omitted)" in result.text


def test_vitest_keeps_the_values_and_the_location(store) -> None:
    raw = (
        "\n".join(f" ✓ src/m{i}.test.ts (12 tests) 9ms" for i in range(60))
        + "\n FAIL  src/cart.test.ts > total\nAssertionError: expected 100 to be 118\n\n"
        "- Expected\n+ Received\n\n- 118\n+ 100\n\n ❯ src/cart.test.ts:3:45\n"
        " Test Files  1 failed | 60 passed (61)\n      Tests  1 failed | 720 passed (721)\n"
    )
    result = distill_output(raw, command="npx vitest run", exit_code=1, store=store)
    assert result.distilled
    for fact in ("- 118", "+ 100", "src/cart.test.ts:3:45", "1 failed | 720 passed"):
        assert fact in result.text
    assert "m7.test.ts" not in result.text


def test_a_rust_error_keeps_its_location_and_explanation(store) -> None:
    errors = "\n".join(
        f"error[E0308]: mismatched types\n  --> src/lib.rs:{i}:12\n   |\n"
        f"{i} |   let y: u8 = 300i32;\n   |               ^^^^^^ expected `u8`, found `i32`\n"
        for i in range(10, 16)
    )
    raw = "   Compiling dep v1.0\n" * 80 + errors + "\n" + "trailer\n" * 13
    result = distill_output(raw, command="cargo build", exit_code=101, store=store)
    assert result.distilled
    for i in range(10, 16):
        assert f"--> src/lib.rs:{i}:12" in result.text
    assert result.text.count("expected `u8`, found `i32`") == 6


def test_errors_of_other_compilers_keep_their_detail(store) -> None:
    noise = "   Compiling dep v1.0\n" * 60
    rust = "".join(
        f"error[E0308]: mismatched types\n --> src/l.rs:{i}:9\n  |\n{i} | let y: u8 = 1i32;\n"
        f"  |             ^^^^ expected `u8`, found `i32` #{i}\n\n"
        for i in range(10, 20)
    )
    cargo = distill_output(noise + rust, command="cargo test", exit_code=101, store=store)
    go = "".join(
        f"./m{i}.go:12:9: not enough arguments in call\n\thave (int{i})\n\twant (int{i}, bool)\n"
        for i in range(12)
    )
    built = distill_output(noise + go, command="make", exit_code=1, store=store)
    link = "".join(f"m{i}.c:(.text+0x10): undefined reference to 'foo{i}'\n" for i in range(20))
    linked = distill_output(noise + link + "x\n" * 13, command="make", exit_code=2, store=store)
    assert cargo.distilled and built.distilled and linked.distilled
    assert all(f"found `i32` #{i}\n" in cargo.text for i in range(10, 20))
    assert all(f"want (int{i}, bool)" in built.text for i in range(12))
    assert all(f"'foo{i}'" in linked.text for i in range(20))


def test_a_vitest_suite_without_tests_says_so(store) -> None:
    raw = "\n".join(f" ✓ src/m{i}.test.ts (12 tests) 9ms" for i in range(60)) + (
        "\n FAIL  src/a.test.ts\nError: cannot import x\n\n"
        " Test Files  1 failed (1)\n      Tests  no tests\n"
    )
    result = distill_output(raw, command="npx vitest run", exit_code=1, store=store)
    assert result.distilled
    assert "Tests  no tests" in result.text


def test_a_go_test_says_how_many_lines_it_left_out() -> None:
    raw = (
        "=== RUN   TestA\n"
        + "\n".join(f"    a_test.go:{i}: case {i}: got 1, want 2" for i in range(50))
        + "\n--- FAIL: TestA (0.00s)\nFAIL\nexit status 1"
    )
    out = filter_registry.get("test_output").distill(raw, command="go test -v")
    assert "... (30 lines elided) ..." in out


def test_a_varied_log_keeps_the_exception_in_the_middle(store) -> None:
    words = [f"{a}{b}" for a in "abcdefghijklmno" for b in "pqrstuvwxyz"]
    lines = [f"2026-12-27 10:00:00 INFO {w} step finished" for w in words]
    lines[3] = "2026-12-27 10:00:00 ERROR charge failed"
    lines[70] = "app.billing.PaymentError: gateway returned 502"
    result = distill_output("\n".join(lines), command="tail -200 app.log", store=store)
    assert result.distilled
    assert "PaymentError: gateway returned 502" in result.text


@pytest.mark.parametrize("command", ["tail -n 100 package.json", "tail -n +20 package.json"])
def test_the_end_of_a_source_file_is_no_log(command: str, store) -> None:
    raw = "\n".join(f'    "script-{i}": "node scripts/step{i}.mjs",' for i in range(60))
    result = distill_output(raw, command=command, store=store)
    assert not result.distilled
    assert result.text == raw


@pytest.mark.parametrize(
    "line",
    [
        "2026-12-27 10:00:00 INFO tick {}",
        "Dec 27 10:00:00 host cron[{}]: session opened",
        "2026/12/27 10:00:00 worker {} started",
        '10.0.0.{} - - [27/Dec/2026:10:00:00 +0000] "GET /health HTTP/1.1" 200 2',
        '{{"level":30,"pid":{},"msg":"request completed"}}',
    ],
)
@pytest.mark.parametrize("file", ["server.log", "server.log.1", "/var/log/messages"])
def test_the_end_of_a_log_still_collapses(line: str, file: str, store) -> None:
    raw = "\n".join(line.format(i) for i in range(100))
    result = distill_output(raw, command=f"tail -n 100 {file}", store=store)
    assert result.filter_name == "logs"
    assert "(x100 similar)" in result.text


# -- colours -------------------------------------------------------------------


def test_coloured_output_is_filtered_like_plain_output(store) -> None:
    plain = "\n".join(
        f"src/m{i}.ts:{i}:7 - error TS2322: Type 'a' is not 'b'.\n\n{i} const x = y;\n   ~~~~~\n"
        for i in range(1, 25)
    )
    coloured = re.sub(r"(src/m\d+\.ts):(\d+)", "\x1b[96m\\1\x1b[0m:\x1b[93m\\2\x1b[0m", plain)
    coloured = coloured.replace("error", "\x1b[91merror\x1b[0m\x1b[90m")
    result = distill_output(coloured, command="npx tsc --pretty", exit_code=2, store=store)
    assert result.distilled
    assert "\x1b" not in result.text
    for i in range(1, 25):
        assert f"src/m{i}.ts:{i}:7 - error TS2322" in result.text
    assert store.get(result.ref) == coloured


def test_strip_ansi_covers_colours_and_links() -> None:
    link = "\x1b]8;;https://x.y\x1b\\label\x1b]8;;\x07"
    assert strip_ansi(f"\x1b[1;31mred\x1b[0m {link}\x1b[2K end") == "red label end"


def test_a_diff_that_marks_words_by_colour_is_left_alone(store) -> None:
    raw = "\x1b[1mdiff --git a/x b/x\x1b[m\n\x1b[36m@@ -1,400 +1,400 @@\x1b[m\n" + (
        "same \x1b[31mold\x1b[m\x1b[32mnew\x1b[m\n" * 400
    )
    result = distill_output(raw, command="git diff --color-words", store=store)
    assert result.text == raw


# -- searches and logs ---------------------------------------------------------


def test_every_match_is_shown_up_to_the_limit(store) -> None:
    raw = "\n".join(
        f"packages/core/src/a/rather/long/path/m{i // 23}.py:{i}:    call_{i}(x)"
        for i in range(1, 201)
    )
    result = distill_output(raw, command="git grep -n call_", store=store)
    assert result.distilled
    for i in range(1, 201):
        assert f"L{i}:     call_{i}(x)" in result.text
    flood = distill_output(raw + "\nsrc/z.py:9:call_z", command="git grep -n call_", store=store)
    assert "call_57(" not in flood.text


def test_a_search_keeps_its_warnings_and_marks_a_cut_line(store) -> None:
    raw = (
        "\n".join(f"packages/core/src/a/long/path/mod.py:{i}:hit" for i in range(80))
        + "\ndist/app.min.js:1:"
        + "x" * 5000
        + "\ngrep: secrets: Permission denied\nBinary file a.bin matches"
    )
    result = distill_output(raw, command="grep -rn hit .", store=store)
    assert "grep: secrets: Permission denied" in result.text
    assert "Binary file a.bin matches" in result.text
    assert "(4500 more characters)" in result.text


def test_compiler_errors_and_logs_are_not_taken_for_matches() -> None:
    search = filter_registry.get("search_results")
    assert not search.matches_content("\n".join(f"a.c:{i}:1: error: x" for i in range(300)))
    assert not search.matches_content("\n".join(f"10:12:{i:02}: started" for i in range(60)))


@pytest.mark.parametrize(
    "option", ["--stat", "--name-only", "--name-status", "--format=%H%n%b", "--pretty=fuller"]
)
def test_a_log_asked_for_more_is_left_alone(store, option: str) -> None:
    raw = "\n".join(f"{commit}\n\nsrc/changed_{i}.py" for i, commit in enumerate([_log(5)] * 5))
    assert distill_output(raw, command=f"git log {option} -25", store=store).text == raw


def test_a_log_keeps_branches_and_tags(store) -> None:
    raw = _log(15).replace("commit a1b2c3d0000", "commit a1b2c3d0000 (HEAD -> main, tag: v1.2)")
    result = distill_output(raw, command="git log -15", store=store)
    assert "(HEAD -> main, tag: v1.2)" in result.text


def test_ls_with_iso_dates_keeps_whole_names(store) -> None:
    raw = "\n".join(
        f"-rw-r--r-- 1 ann staff 10 2026-12-27 10:12 my file {i}.txt" for i in range(60)
    )
    assert distill_output(raw, command="ls -la", store=store).text == raw


# -- size ----------------------------------------------------------------------


@pytest.mark.parametrize("unit", ["1", " ", "a.b:1", "| ", "x (", '"', "-", "\x1b["])
def test_a_very_long_line_is_filtered_in_linear_time(store, unit: str) -> None:
    line = " a" + (unit * 200_000)[:200_000]
    raw = f"{line}\n" + "x\n" * 60 + line
    started = time.perf_counter()
    for command in ("make", "git diff --stat", "ls -la", "grep x", "pytest", "eslint", "pip install"):
        distill_output(raw, command=command, store=store)
    assert time.perf_counter() - started < 20


@pytest.mark.parametrize(
    "fact",
    [
        "src/foo.go:42",
        "tee: build.log: No space left on device",
        "make: ./gen.sh: No such file or directory",
        "sh: 1: protoc: command not found",
    ],
)
def test_a_lone_fact_between_progress_lines_stays(fact):
    progress = [f"  Compiling part{i} v0.{i}" for i in range(60)]
    text = "\n".join([*progress[:30], fact, *progress[30:]])
    out = distill_output(text, command="make", exit_code=1).text
    assert fact in out
    assert len(out) < len(text)
