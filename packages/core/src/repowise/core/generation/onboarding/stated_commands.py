"""The commands a repository states for working on it, each with the line that says so.

A README often stops at the install. How to build, test and lint is stated in
the files that do it: a Makefile or justfile, tox, the task tables of
``pyproject.toml``, and the CI workflows that run on a pull request. Every
command here is copied from one of them, or is the runner's own way to ask for
a name declared there (``make test``), never inferred from a tool's presence.

``package.json`` scripts are read by the Getting Started builder itself, which
also knows the package manager.
"""

from __future__ import annotations

import configparser
import re
import tomllib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ...ingestion.special_handlers import iter_make_targets

_MAX_FILE_BYTES = 200_000
_MAX_COMMANDS = 16
_MAX_PER_FILE = 8
_MAX_LENGTH = 160

#: First word of a task name that a contributor runs, in the order they run it.
_TASK_ORDER = (
    "install", "setup", "bootstrap", "init", "deps", "dev", "run", "start", "serve", "up",
    "build", "compile", "test", "tests", "check", "lint", "format", "fmt", "typecheck", "docs",
)
_TASK_RANK = {word: rank for rank, word in enumerate(_TASK_ORDER)}
_WORD_BREAK = re.compile(r"[-_:./]")

#: A just recipe's head: its name, its parameters, a colon that is no assignment.
_RECIPE = re.compile(r"^@?([A-Za-z_][\w-]*)([^:]*):(?!=)")

#: A CI line worth retyping starts with a build tool, a test runner or a script of
#: the repository; what is left of a shell script is plumbing.
_CI_TOOL = re.compile(
    r"(?:make|just|task|tox|nox|pytest|coverage|mypy|ruff|pre-commit|uv|poetry|pdm|hatch|pipenv|pip3?"
    r"|python3?|npm|pnpm|yarn|bun|deno|eslint|composer|phpunit|cargo|go|gofmt|golangci-lint|mvn"
    r"|gradle|dotnet|bundle|rake|rspec|mix|sbt|swift|cmake|ctest|meson|ninja|bazel|flutter|dart"
    r"|melos|zig|stack|cabal|\./[\w./-]+)(?:\s|$)"
)
_CI_WORK = re.compile(
    r"(?<![\w.])(?:install|sync|ci|build|restore|test|tests|pytest|ctest|check|lint|clippy|vet|fmt"
    r"|format|verify|typecheck|type-check|mypy|ruff|eslint|tox|nox)(?![\w=])",
    re.IGNORECASE,
)
#: Values and pipes only the CI run has, and a line that goes on below.
_CI_ONLY = re.compile(r"[$|`]|<<|>>|\\$")
#: An install of the project's own dependencies, not of a tool the runner lacks.
_INSTALLS = re.compile(r"\b(?:install|clean-install)\b(.*)")
_OWN_INSTALL = re.compile(r"(?:\s+(?:-r|-e|--group|--extra|--with|-c)[ =]\S+|\s+-\S+|\s+\.\S*)*\s*")
_LEAVES_ROOT = re.compile(r"\s*(?:cd|pushd|Set-Location)\b")


@dataclass(frozen=True)
class StatedCommand:
    """One command, as typed from the repository root, and where it is stated."""

    command: str
    path: str
    line: int

    @property
    def cite(self) -> str:
        return f"{self.path}:{self.line}"


def stated_commands(root: Path | str | None) -> list[StatedCommand]:
    """The commands the repository at *root* states, task files first, without repeats."""
    if root is None:
        return []
    base = Path(root)
    found = [*_make(base), *_just(base), *_tox(base), *_pyproject(base), *_ci(base)]
    first: dict[str, StatedCommand] = {}
    for command in found:
        if len(command.command) <= _MAX_LENGTH and "`" not in command.command:
            first.setdefault(command.command, command)
    return list(first.values())[:_MAX_COMMANDS]


def _text(file: Path) -> str:
    try:
        if file.stat().st_size > _MAX_FILE_BYTES:
            return ""
        return file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _root_file(root: Path, *names: str) -> tuple[str, str]:
    """``(name, text)`` of the first of *names* at the root, as the file system spells it."""
    try:
        present = {p.name.lower(): p.name for p in root.iterdir() if p.is_file()}
    except OSError:
        return "", ""
    name = next((present[n] for n in names if n in present), "")
    return name, _text(root / name) if name else ""


def _tasks(runner: str, path: str, names: Iterable[tuple[str, int]]) -> list[StatedCommand]:
    """The declared *names* a contributor runs, in the order they would run them.

    At most two that start with the same word, the plainest first: a Makefile
    declares one ``build-<platform>`` per platform.
    """
    by_word: dict[str, list[tuple[int, int, str]]] = {}
    for name, line in dict(names).items():
        word = _WORD_BREAK.split(name, maxsplit=1)[0].lower()
        if word in _TASK_RANK:
            by_word.setdefault(word, []).append((len(name), line, name))
    return [
        StatedCommand(f"{runner} {name}", path, line)
        for word in sorted(by_word, key=_TASK_RANK.__getitem__)
        for _, line, name in sorted(by_word[word])[:2]
    ][:_MAX_PER_FILE]


def _make(root: Path) -> list[StatedCommand]:
    name, text = _root_file(root, "gnumakefile", "makefile")
    # A target built from a variable or a pattern has no name to type.
    targets = ((t, n) for t, n in iter_make_targets(text) if not re.search(r"[$%/]", t))
    return _tasks("make", name, targets)


def _just(root: Path) -> list[StatedCommand]:
    name, text = _root_file(root, "justfile", ".justfile")
    recipes = []
    for number, line in enumerate(text.splitlines(), 1):
        match = _RECIPE.match(line)
        # A parameter without a default must be given: the bare name does not run.
        if match and not [p for p in match[2].split() if "=" not in p and p[0] != "*"]:
            recipes.append((match[1], number))
    return _tasks("just", name, recipes)


def _tox(root: Path) -> list[StatedCommand]:
    name, text = _root_file(root, "tox.ini")
    parser = configparser.RawConfigParser(strict=False)
    try:
        parser.read_string(text)
    except configparser.Error:
        return []
    out = []
    for section in parser.sections():
        if section != "testenv" and not re.fullmatch(r"testenv:[\w.-]+", section):
            continue
        env = section.partition(":")[2]
        if env and not parser.has_option(section, "commands"):
            continue
        line = _line_of(text, f"[{section}]")
        out.append(StatedCommand(f"tox -e {env}" if env else "tox", name, line))
    return out[:_MAX_PER_FILE]


def _pyproject(root: Path) -> list[StatedCommand]:
    name, text = _root_file(root, "pyproject.toml")
    try:
        tool = tomllib.loads(text).get("tool", {}) if "[tool." in text else {}
    except tomllib.TOMLDecodeError:
        return []
    tables = [
        ("poe", _table(tool, "poe", "tasks")),
        ("pdm run", _table(tool, "pdm", "scripts")),
        ("hatch run", _table(tool, "hatch", "envs", "default", "scripts")),
        ("task", _table(tool, "taskipy", "tasks")),
    ]
    out: list[StatedCommand] = []
    for runner, table in tables:
        names = [(str(key), _line_of(text, str(key))) for key in table if str(key)[:1] != "_"]
        out += _tasks(runner, name, names)
    return out


def _table(tool: Any, *keys: str) -> dict[str, Any]:
    for key in keys:
        tool = tool.get(key) if isinstance(tool, dict) else None
    return tool if isinstance(tool, dict) else {}


def _ci(root: Path) -> list[StatedCommand]:
    """What the CI that checks a change runs, line by line."""
    folder = root / ".github" / "workflows"
    try:
        files = sorted(p for p in folder.iterdir() if p.suffix in (".yml", ".yaml"))
    except OSError:
        files = []
    out: list[StatedCommand] = []
    for file in (*files, root / ".gitlab-ci.yml"):
        text = _text(file)
        path = file.relative_to(root).as_posix()
        commands = dict.fromkeys(c for block in _run_blocks(text) for c in _retypable(block))
        out += [StatedCommand(c, path, _line_of(text, c)) for c in commands][:_MAX_PER_FILE]
    return out


def _run_blocks(text: str) -> Iterator[str]:
    """The shell the CI of *text* runs, block by block."""
    try:
        config = yaml.safe_load(text)
    except yaml.YAMLError:
        return
    if not isinstance(config, dict):
        return
    yield from _github(config) if isinstance(config.get("jobs"), dict) else _gitlab(config)


def _gitlab(config: dict[Any, Any]) -> Iterator[str]:
    for job in config.values():
        script = job.get("script") if isinstance(job, dict) else None
        if isinstance(script, (str, list)):
            yield script if isinstance(script, str) else "\n".join(map(str, script))


def _github(config: dict[Any, Any]) -> Iterator[str]:
    """What a workflow that checks a pull request runs from the repository's root."""
    # YAML 1.1 reads the bare key ``on`` as true.
    if "pull_request" not in (config.get("on", config.get(True)) or ()) or _elsewhere(config):
        return
    for job in config["jobs"].values():
        if not isinstance(job, dict) or _elsewhere(job):
            continue
        for step in job.get("steps") or ():
            if isinstance(step, dict) and not step.get("working-directory"):
                yield str(step.get("run") or "")


def _elsewhere(scope: dict[str, Any]) -> bool:
    """Whether a workflow or job runs its steps from another directory."""
    return bool(_table(scope, "defaults", "run").get("working-directory"))


def _retypable(block: str) -> Iterator[str]:
    """The lines of *block* a contributor can type as they stand."""
    continued = False
    for line in block.splitlines():
        command = line.strip()
        inside, continued = continued, command.endswith("\\")
        if _LEAVES_ROOT.match(command):
            return  # what follows runs from there
        # An indented line sits in a loop or a condition.
        if inside or line[:1].isspace() or not _CI_TOOL.match(command):
            continue
        installs = _INSTALLS.search(command)
        if installs and not _OWN_INSTALL.fullmatch(installs[1]):
            continue
        if _CI_WORK.search(command) and not _CI_ONLY.search(command):
            yield command


def _line_of(text: str, needle: str) -> int:
    """The line of *text* that states *needle*: one ending in it, else one holding it."""
    lines = text.splitlines()
    for states in (lambda line: line.rstrip().endswith(needle), lambda line: needle in line):
        for number, line in enumerate(lines, 1):
            if states(line):
                return number
    return 1
