"""Parse Ruby manifests: a ``Gemfile`` and ``*.gemspec`` files.

A ``Gemfile`` is Ruby; it is read statement by statement here, never run.
A ``gem`` with a literal name is a dependency, dev when every group around it
(``group ... do`` blocks and ``group:`` / ``groups:`` options) is
``development`` or ``test``. A ``path:`` gem, a gem in a ``path ... do``
block and the ``gemspec`` line are the repo's own code and are skipped; git
gems are external. A gem whose name or groups are not literals is skipped,
and a file whose blocks do not balance declares nothing: a dependency that
cannot be read for certain is never guessed.

A ``*.gemspec`` declares ``add_dependency`` / ``add_runtime_dependency`` as
runtime and ``add_development_dependency`` as dev. Gems the repo's own
gemspecs name are dropped by the extractor (:func:`own_gems`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from pathlib import Path

from .base import ExternalSystemRecord
from .classifier import classify, display_name_for
from .io_kind import classify_io_kind

filenames: tuple[str, ...] = ("Gemfile",)
ecosystem: str = "gem"

_DEV_GROUPS = frozenset({"development", "test"})

# A string literal, or a comment (which a ``#`` inside a string does not start).
_STRING_OR_COMMENT = re.compile(r""""(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|(#.*)""")
_STRING = re.compile(r""""(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'""")
_NAME = r"""(?P<q>["'])(?P<name>[A-Za-z0-9][A-Za-z0-9_.\-]*)(?P=q)(?P<rest>.*)"""
_GEM = re.compile(rf"gem\s*\(?\s*{_NAME}")
_GEMSPEC_DEP = re.compile(rf"\.add_(?P<kind>runtime_|development_)?dependency\s*\(?\s*{_NAME}")
# The version strings that follow a name: ``, "~> 7.1", ">= 7.1.2"``, or in a list
# of nothing else.
_VERSION = r"""(?:"[^"]*"|'[^']*')"""
_VERSIONS = re.compile(rf"(?:\s*,\s*(?:{_VERSION}|\[\s*{_VERSION}(?:\s*,\s*{_VERSION})*\s*\]))*")
# How RubyGems writes a string in a gemspec it generates: ``%q<rack>.freeze``.
_PERCENT_Q = re.compile(r"%q<([^<>]*)>")
_FREEZE = re.compile(r"""(?<=["'])\.freeze\b""")
_OPENER = re.compile(r"(if|unless|case|while|until|begin|def|class|module)\b")
_ENDS_WITH_DO = re.compile(r"\bdo(\s*\|[^|]*\|)?$")
_PATH_OPTION = re.compile(r"(?<![\w:])path:|:path\s*=>")
_GROUP_KEY = re.compile(r"(?<![\w:])groups?:|:groups?\s*=>")
_GROUP_OPTION = re.compile(
    r"""(?<![\w:])(?:groups?:|:groups?\s*=>)\s*(\[[^\]]*\]|%[iw]\[[^\]]*\]|:\w+|"\w+"|'\w+')"""
)
_GROUP_NAME = re.compile(r""":(\w+)|"(\w+)"|'(\w+)'""")


def parse(manifest_path: Path, repo_root: Path) -> list[ExternalSystemRecord]:
    try:
        text = manifest_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    declared_in = manifest_path.relative_to(repo_root).as_posix()
    is_gemspec = manifest_path.name.endswith(".gemspec")
    deps = _gemspec_deps(text) if is_gemspec else _gemfile_deps(text)
    # A gem declared to run as well as for dev is runtime, as in composer.json.
    by_name: dict[str, tuple[str | None, bool]] = {}
    for name, version, is_dev in deps or ():
        if name not in by_name or (by_name[name][1] and not is_dev):
            by_name[name] = (version, is_dev)
    return [
        ExternalSystemRecord(
            name=name,
            ecosystem=ecosystem,
            declared_in=declared_in,
            version=version,
            display_name=display_name_for(name),
            category=classify(name),
            io_kind=classify_io_kind(name),
            is_dev_dep=is_dev,
        )
        for name, (version, is_dev) in by_name.items()
    ]


def own_gems(manifest_paths: Iterable[Path]) -> set[str]:
    """The gems the repo's own ``*.gemspec`` files among *manifest_paths* name."""
    from ..resolvers.ruby import gemspec_name  # lazy: resolvers import this package

    names: set[str] = set()
    for path in manifest_paths:
        if path.name.endswith(".gemspec"):
            try:
                names.add(gemspec_name(path.read_text(encoding="utf-8"), path.name))
            except (OSError, UnicodeDecodeError):
                continue
    return names


def _statements(text: str) -> Iterator[str]:
    """Each statement with its comment removed; a call broken over lines is joined."""
    pending = ""
    for raw in text.splitlines():
        if raw.startswith("__END__"):
            break
        code = _STRING_OR_COMMENT.sub(lambda m: "" if m.group(1) else m.group(0), raw).strip()
        if not code:
            continue
        pending = f"{pending} {code}" if pending else code
        masked = _STRING.sub('""', pending)
        open_brackets = sum(masked.count(c) for c in "([{") - sum(masked.count(c) for c in ")]}")
        if masked.endswith((",", "\\")) or open_brackets > 0:
            continue
        yield pending
        pending = ""
    if pending:
        yield pending


def _gemfile_deps(text: str) -> list[tuple[str, str | None, bool]] | None:
    # One frame per open block: ("group", names or None when unreadable),
    # ("path", None) or ("other", None).
    frames: list[tuple[str, frozenset[str] | None]] = []
    deps: list[tuple[str, str | None, bool]] = []
    for statement in _statements(text):
        masked = _STRING.sub('""', statement)
        if re.match(r"end\b", masked):
            if not frames:
                return None
            frames.pop()
            continue
        match = _GEM.match(statement)
        if match is not None:
            dep = _gem(match, frames)
            if dep is not None:
                deps.append(dep)
            continue
        if _ENDS_WITH_DO.search(masked) or (
            _OPENER.match(masked) and not re.search(r"\bend$", masked)
        ):
            frames.append(_frame(statement))
    return None if frames else deps


def _frame(statement: str) -> tuple[str, frozenset[str] | None]:
    head = re.match(r"(group|path)\b\s*(.*?)\s*\bdo\b", statement)
    if head is None:
        return ("other", None)
    if head.group(1) == "path":
        return ("path", None)
    return ("group", _group_names(head.group(2)))


def _gem(
    match: re.Match[str], frames: list[tuple[str, frozenset[str] | None]]
) -> tuple[str, str | None, bool] | None:
    name, rest = match.group("name"), match.group("rest")
    masked = _STRING.sub('""', rest)
    if _PATH_OPTION.search(masked) or any(kind == "path" for kind, _ in frames):
        return None
    groups: set[str] = set()
    for kind, names in frames:
        if kind == "group":
            if names is None:
                return None
            groups |= names
    if _GROUP_KEY.search(masked):
        option = _GROUP_OPTION.search(rest)
        names = _group_names(option.group(1)) if option else None
        if names is None:
            return None
        groups |= names
    return name, _version(rest), bool(groups) and groups <= _DEV_GROUPS


def _group_names(args: str) -> frozenset[str] | None:
    """The names in ``:test, "dev"``, ``[:a, :b]`` or ``%i[a b]``; None when one
    is not a literal (``*custom_groups``). Options (``optional: true``) are no name."""
    args = args.strip().removeprefix("(").removesuffix(")").strip()
    words = re.fullmatch(r"%[iw]\[([^\]]*)\]", args)
    if words is not None:
        return frozenset(words.group(1).split()) or None
    names: set[str] = set()
    for item in filter(None, (p.strip() for p in args.strip("[]").split(","))):
        if re.fullmatch(r"\w+:\s*\S.*", item):
            continue
        literal = _GROUP_NAME.fullmatch(item)
        if literal is None:
            return None
        names.add(next(g for g in literal.groups() if g))
    return frozenset(names) or None


def _gemspec_deps(text: str) -> list[tuple[str, str | None, bool]]:
    deps: list[tuple[str, str | None, bool]] = []
    for statement in _statements(text):
        statement = _FREEZE.sub("", _PERCENT_Q.sub(r'"\1"', statement))
        match = _GEMSPEC_DEP.search(statement)
        if match is not None:
            is_dev = match.group("kind") == "development_"
            deps.append((match.group("name"), _version(match.group("rest")), is_dev))
    return deps


def _version(rest: str) -> str | None:
    """The literal version constraints after a name, joined; None when there are none."""
    literals = _VERSIONS.match(rest)
    found = _STRING.findall(literals.group(0)) if literals else []
    return ", ".join(s[1:-1] for s in found) or None
