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
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ...config_text import load_toml
from ...ingestion.special_handlers import iter_make_targets

_MAX_FILE_BYTES = 200_000
_MAKEFILES = ("gnumakefile", "makefile")
_JUSTFILES = ("justfile", ".justfile")
_ROOT_FILES = frozenset({*_MAKEFILES, *_JUSTFILES, "tox.ini", "pyproject.toml", ".gitlab-ci.yml"})
_MAX_COMMANDS = 16
_MAX_PER_FILE = 8
_MAX_LENGTH = 160

#: First word of a task name that a contributor runs, in the order they run it.
_TASK_ORDER = (
    "install",
    "setup",
    "bootstrap",
    "init",
    "deps",
    "dev",
    "run",
    "start",
    "serve",
    "up",
    "build",
    "compile",
    "test",
    "tests",
    "check",
    "lint",
    "format",
    "fmt",
    "typecheck",
    "docs",
)
_TASK_RANK = {word: rank for rank, word in enumerate(_TASK_ORDER)}
#: A name that is one word to a shell; a quoted TOML key may hold anything.
_TASK_NAME = re.compile(r"[\w.:/-]+")
_WORD_BREAK = re.compile(r"[-_:./]")

#: A just recipe's head: its name, its parameters, a colon that is no assignment.
_RECIPE = re.compile(r"^@?([A-Za-z_][\w-]*)([^:]*):(?!=)")

#: A CI line worth retyping starts with a build tool, a test runner or a script of
#: the repository; what is left of a shell script is plumbing.
_CI_TOOL = re.compile(
    r"(?:make|just|task|tox|nox|pytest|coverage|mypy|ruff|flake8|pylint|black|pre-commit|uv|poetry|pdm|hatch|pipenv|pip3?"
    r"|python3?|npm|pnpm|yarn|bun|deno|eslint|composer|phpunit|cargo|go|gofmt|golangci-lint|mvn"
    r"|gradle|dotnet|bundle|rake|rspec|mix|sbt|swift|cmake|ctest|meson|ninja|bazel|flutter|dart"
    r"|melos|zig|stack|cabal|\./[\w./-]+)(?:\s|$)"
)
_CI_WORK = re.compile(
    r"(?<![\w.])(?:install|sync|ci|build|restore|test|tests|pytest|ctest|check|lint|clippy|vet|fmt"
    r"|format|verify|typecheck|type-check|mypy|ruff|flake8|pylint|black|eslint|tox|nox)(?![\w=])",
    re.IGNORECASE,
)
#: Values, pipes and background jobs only the CI run has, a line that goes on
#: below, a look at a version, and what changes the world.
_CI_ONLY = re.compile(
    r"[$|`]|<<|>>|\\$|(?<![&>])&(?![&>])|\s--version\b|\b(?:publish|deploy|push|upload)\b(?!/)"
)
#: An install of the project's own dependencies, not of a tool the runner lacks.
_INSTALLS = re.compile(r"\b(?:install|clean-install)\b(.*)")
_OWN_INSTALL = re.compile(r"(?:\s+(?:-r|-e|--group|--extra|--with|-c)[ =]\S+|\s+-\S+|\s+\.\S*)*\s*")
#: The condition of a step or job that a pull request does not meet.
_NOT_ON_CHANGE = re.compile(
    r"event_name\s*==\s*['\"](?!pull_request)|event_name\s*!=\s*['\"]pull_request|github\.ref\b"
    r"|refs/(?:heads|tags)"
)
_JOINED = re.compile(r"&&|;")
_ON_CHANGE = re.compile(r"event_name\s*==\s*['\"]pull_request")
_LEAVES_ROOT = re.compile(r"(?:^|[;&|(])\s*(?:cd|pushd|Set-Location)\b")
#: Makefile text kept in a variable, which only looks like rules.
_MAKE_DEFINE = re.compile(r"^define\b.*?^endef\b", re.MULTILINE | re.DOTALL)


@dataclass(frozen=True)
class StatedCommand:
    """One command, as typed from the repository root, and where it is stated."""

    command: str
    path: str
    line: int

    @property
    def cite(self) -> str:
        return f"{self.path}:{self.line}"


def may_state_commands(path: str) -> bool:
    """Whether :func:`stated_commands` reads the file at *path*."""
    low = path.lower()
    return low in _ROOT_FILES or (
        path.startswith(".github/workflows/") and low.endswith((".yml", ".yaml"))
    )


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
        return file.read_text(encoding="utf-8", errors="replace").removeprefix("\ufeff")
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
        if word in _TASK_RANK and _TASK_NAME.fullmatch(name):
            by_word.setdefault(word, []).append((len(name), line, name))
    return [
        StatedCommand(f"{runner} {name}", path, line)
        for word in sorted(by_word, key=_TASK_RANK.__getitem__)
        for _, line, name in sorted(by_word[word])[:2]
    ][:_MAX_PER_FILE]


def _make(root: Path) -> list[StatedCommand]:
    name, text = _root_file(root, *_MAKEFILES)
    text = _MAKE_DEFINE.sub(lambda m: "\n" * m[0].count("\n"), text)
    # A target built from a variable or a pattern has no name to type.
    targets = ((t, n) for t, n in iter_make_targets(text) if not re.search(r"[$%/]", t))
    return _tasks("make", name, targets)


def _just(root: Path) -> list[StatedCommand]:
    name, text = _root_file(root, *_JUSTFILES)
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
        line = _header_line(text, f"[{section}]")
        out.append(StatedCommand(f"tox -e {env}" if env else "tox", name, line))
    return out[:_MAX_PER_FILE]


def _pyproject(root: Path) -> list[StatedCommand]:
    name, text = _root_file(root, "pyproject.toml")
    try:
        tool = load_toml(text, name).get("tool", {}) if "[tool." in text else {}
    except (ValueError, RecursionError):  # bad TOML, a number or a nesting past the limits
        return []
    tables = [
        ("poe", "poe.tasks"),
        ("pdm run", "pdm.scripts"),
        ("hatch run", "hatch.envs.default.scripts"),
        ("task", "taskipy.tasks"),
    ]
    out: list[StatedCommand] = []
    for runner, table in tables:
        lines = {k: _key_line(text, f"tool.{table}", k) for k in _table(tool, *table.split("."))}
        out += _tasks(runner, name, [(k, n) for k, n in lines.items() if n and k[:1] != "_"])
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
        path = file.relative_to(root).as_posix()
        first: dict[str, int] = {}
        text = _text(file)
        written = text.splitlines()
        for shell in _shells(text):
            for number, command in _retypable(shell):
                if command in written[number - 1]:  # a quoted value can hold escapes
                    first.setdefault(command, number)
        out += [StatedCommand(c, path, number) for c, number in first.items()][:_MAX_PER_FILE]
    return out


#: A script as the file has it: the number and the text of each line.
_Shell = list[tuple[int, str]]


def _shells(text: str) -> Iterator[_Shell]:
    """The scripts the CI file *text* runs on a change, from the repository's root.

    Read from the YAML nodes, not the loaded values: they keep the line of each
    script, and a value of an unexpected type cannot fail to load.
    """
    try:
        config = _keys(yaml.compose(text, Loader=yaml.SafeLoader))
    except (yaml.YAMLError, ValueError, RecursionError):
        return
    yield from _github(config) if "jobs" in config else _gitlab(config, text)


def _keys(node: yaml.Node | None) -> dict[str, yaml.Node]:
    if not isinstance(node, yaml.MappingNode):
        return {}
    return {key.value: value for key, value in node.value if isinstance(key, yaml.ScalarNode)}


def _names(node: yaml.Node | None) -> set[str]:
    """The names *node* lists: one word, a sequence of them or the keys of a mapping."""
    if isinstance(node, yaml.SequenceNode):
        return {item.value for item in node.value if isinstance(item, yaml.ScalarNode)}
    return {node.value} if isinstance(node, yaml.ScalarNode) else set(_keys(node))


def _gitlab(config: dict[str, yaml.Node], text: str) -> Iterator[_Shell]:
    default = _keys(config.get("default"))
    for name, node in config.items():
        job = _keys(node)
        if name.startswith("."):
            continue  # a template: the jobs that extend it say where it runs
        limits = [job[key] for key in ("rules", "only") if key in job]
        if "environment" in job or "when" in job:
            continue  # it deploys, or waits for someone
        said = " ".join(text[n.start_mark.index : n.end_mark.index] for n in limits)
        if limits and ("merge_request" not in said or "never" in said or "!=" in said):
            continue
        if any("merge_request" in ref for ref in _names(job.get("except"))):
            continue
        if "script" not in job:
            continue
        # One shell runs both, so a `cd` in the first holds for the second.
        setup = (
            job.get("before_script") or default.get("before_script") or config.get("before_script")
        )
        yield [
            line
            for part in (setup, job["script"])
            for item in _items(part)
            for line in _lines(item)
        ]


def _items(node: yaml.Node | None) -> list[yaml.Node | None]:
    return node.value if isinstance(node, yaml.SequenceNode) else [node]


def _github(config: dict[str, yaml.Node]) -> Iterator[_Shell]:
    if "pull_request" not in _names(config.get("on")) or _elsewhere(config):
        return
    for job in map(_keys, _keys(config["jobs"]).values()):
        steps = job.get("steps")
        if _elsewhere(job) or _skips_change(job) or not isinstance(steps, yaml.SequenceNode):
            continue
        for step in map(_keys, steps.value):
            if "working-directory" not in step and not _skips_change(step):
                yield _lines(step.get("run"))


def _skips_change(scope: dict[str, yaml.Node]) -> bool:
    condition = scope.get("if")
    if not isinstance(condition, yaml.ScalarNode):
        return False
    said = condition.value
    # `push || pull_request` holds on a change too.
    return bool(_NOT_ON_CHANGE.search(said)) and not ("||" in said and _ON_CHANGE.search(said))


def _elsewhere(scope: dict[str, yaml.Node]) -> bool:
    """Whether a workflow or job runs its steps from another directory."""
    return "working-directory" in _keys(_keys(scope.get("defaults")).get("run"))


def _lines(node: yaml.Node | None) -> _Shell:
    """The lines of a script; none where YAML joins lines, as no line then states the command."""
    if not isinstance(node, yaml.ScalarNode):
        return []
    first = node.start_mark.line + 1
    if node.style == "|":
        return list(enumerate(node.value.splitlines(), first + 1))
    return [(first, node.value)] if node.end_mark.line == node.start_mark.line else []


#: A command that ends so takes the next line with it.
_GOES_ON = ("\\", "&&", "||", "|")


def _retypable(shell: _Shell) -> Iterator[tuple[int, str]]:
    """The lines of *shell* a contributor can type as they stand."""
    continued = False
    for number, line in shell:
        command = line.strip()
        inside, continued = continued, command.endswith(_GOES_ON)
        if _LEAVES_ROOT.search(command) or "<<" in command:
            return  # what follows runs from there, or is text for a program
        # An indented line sits in a loop or a condition.
        if inside or continued or line[:1].isspace() or not _CI_TOOL.match(command):
            continue
        if not _CI_ONLY.search(command) and all(map(_is_check, _JOINED.split(command))):
            yield number, command


def _is_check(command: str) -> bool:
    """Whether one command builds or checks the project, or installs what it declares."""
    installs = _INSTALLS.search(command)
    if installs and not _OWN_INSTALL.fullmatch(installs[1]):
        return False
    return bool(_CI_TOOL.match(command.strip()) and _CI_WORK.search(command))


def _header_line(text: str, header: str) -> int:
    """The line of *text* that opens the section *header*, 0 when none does."""
    lines = enumerate(text.splitlines(), 1)
    return next((n for n, line in lines if line.strip().startswith(header)), 0)


def _key_line(text: str, table: str, key: str) -> int:
    """The line of *text* that declares *key* of the TOML *table*, 0 when it is not found."""
    for quote in ("", '"', "'"):
        if own := _header_line(text, f"[{table}.{quote}{key}{quote}]"):
            return own
    if start := _header_line(text, f"[{table}]"):
        declares = re.compile(rf"""\s*["']?{re.escape(key)}["']?\s*=""")
        for number, line in enumerate(text.splitlines()[start:], start + 1):
            if line.lstrip().startswith("["):
                break
            if declares.match(line):
                return number
    return 0
