"""A value in a printed command is one word in the shells of this system, or is not printed."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from repowise.cli.commands.init_cmd._exit import failed_pages_gap
from repowise.core.paste import paste_path, paste_word
from repowise.core.settings.views import cli_value, set_command, undo_command

_BARE = {"plain/path-1.py", "a=b/c"}
_PASTED = [
    "plain/path-1.py",
    "two words",
    "C:\\Users\\new folder\\x",
    "a\\b",
    "x&echo SECOND",
    "a|b<c>d^e;f(g)",
    "a'b&c",
    "a,b",
    "-a.b,+c",
    "@a",
    "a=b/c",
    "https://h.example/p?x=y",
    "#a",
    "~x",
    "{a}",
    "app/(group)/[id]/page.tsx",
    "**/gen/",
    "caf\u00e9",
]
_REFUSED = [
    "%OS%",
    'q"uote',
    "a$(b)",
    "a`b",
    "a!b",
    "a\nb",
    "a\tb",
    "ends in \\",
    "a\u201d & b",
    "a\\\\b",
    "",
    "a=/b",
    "-I/b",
    "@/b",
    "/c/d",
    "a,b={/c",
    "/D:/b",
    "/tmp/,/gen/",
]


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr("repowise.core.paste._WINDOWS", True)


@pytest.mark.parametrize("text", _PASTED)
def test_a_windows_word_is_plain_or_in_double_quotes(windows, text: str) -> None:
    assert paste_word(text) == (text if text in _BARE else f'"{text}"')


@pytest.mark.parametrize("text", _REFUSED)
def test_a_value_no_windows_quoting_carries_is_not_printed(windows, text: str) -> None:
    assert paste_word(text) is None
    assert set_command("wiki_style", text) == "repowise config set wiki_style <value>"
    moved = SimpleNamespace(setting=SimpleNamespace(key="wiki_style"), written_before=text)
    assert undo_command(moved) is None


def test_a_windows_mapping_is_not_printed(windows) -> None:
    assert cli_value({"a": 1}) is None


@pytest.mark.parametrize("text", [*_PASTED, *_REFUSED])
def test_a_posix_word_is_quoted_as_shlex_does(monkeypatch, text: str) -> None:
    monkeypatch.setattr("repowise.core.paste._WINDOWS", False)
    assert paste_word(text) == paste_path(text) == shlex.quote(text)


def test_a_windows_path_keeps_its_folder(windows) -> None:
    assert paste_path("C:\\my dir") == '"C:\\my dir"'
    assert paste_path("C:\\my dir\\") == '"C:/my dir/"'
    assert paste_path("D:\\") == "D:/"
    assert paste_path("\\\\srv\\a b") == '"//srv/a b"'
    assert paste_path('x" & y') == "<path>"


def test_a_page_no_windows_quoting_carries_is_not_named(windows) -> None:
    assert failed_pages_gap(["module_page:a&b"]).endswith('--page "module_page:a&b"')
    assert failed_pages_gap(["module_page:%OS%"]).endswith("repowise generate --unwritten")


@pytest.mark.skipif(sys.platform != "win32", reason="runs the Windows shells")
@pytest.mark.parametrize("shell", ["cmd", "powershell", "bash"])
def test_windows_shells_read_the_word_back(tmp_path, shell: str) -> None:
    from repowise.cli.commands.distill_cmd import _posix_shell

    program = _posix_shell() if shell == "bash" else shutil.which(shell)
    if program is None:
        pytest.skip(f"no {shell}")
    script = tmp_path / "args.py"
    script.write_text("import json, sys; print(json.dumps(sys.argv[1:]))", encoding="utf-8")
    suffix, call, options = {
        "cmd": (".cmd", "@", ["/d", "/c"]),
        "powershell": (".ps1", "& ", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]),
        "bash": (".sh", "", []),
    }[shell]
    python = sys.executable.replace("\\", "/")
    lines = [f'{call}"{python}" "{script.as_posix()}" {paste_word(text)}' for text in _PASTED]
    if shell == "cmd":
        lines.insert(0, "@chcp 65001 >nul")
    batch = tmp_path / f"run{suffix}"
    # PowerShell 5.1 reads a script as UTF-8 only with a BOM.
    encoding = "utf-8-sig" if shell == "powershell" else "utf-8"
    newline = "\n" if shell == "bash" else "\r\n"
    batch.write_text("\n".join(lines) + "\n", encoding=encoding, newline=newline)
    out = subprocess.run(
        [program, *options, str(batch)],
        capture_output=True,
        text=True,
        timeout=120,
        stdin=subprocess.DEVNULL,
    )
    assert [json.loads(line) for line in out.stdout.splitlines()] == [[t] for t in _PASTED]
