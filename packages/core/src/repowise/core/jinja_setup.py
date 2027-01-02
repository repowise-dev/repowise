"""How a repo's own Python sets Jinja's ``trim_blocks`` and ``lstrip_blocks``, read statically.

Both options move the lines Jinja compiles a template to, so the frame
resolver (:func:`repowise.core.frame_resolver.jinja_template_line`) maps a
template frame under every layout the app may have used. :func:`read_jinja_setup`
reads the settings the repo writes in its own code; :func:`run_layouts` keeps
the layouts of the environments a run shows rendering, so a frame maps under
exactly the app's settings where the code says them, and under all four where
it does not.

What is read, per file:

- an ``Environment(...)`` (or a sandboxed or native one) built in a file that
  imports ``jinja2``: its arguments, an option not given Jinja's default (off);
- a ``Jinja2Templates(...)`` (Starlette, FastAPI): its arguments;
- Flask's and Quart's app environment: ``jinja_options`` assigned or updated,
  and ``<app>.jinja_env.trim_blocks = ...``, in a production file that
  imports Flask (or Quart) and builds no environment of its own; an option
  never set is off.

A run that shows a known renderer compiles under it and under every
environment production code builds (a frame in one file does not say which
one rendered). A value that is not a literal ``True`` or ``False``, a ``**``
splat (but Flask's own ``jinja_options``), an ``env=`` handed to
``Jinja2Templates``, and a Flask setting that may not hold (under an ``if``,
``try`` or loop, or in a repo that builds more than one app) read as
unknown. Any other mention of either option's name in a file (set on another
object, a settings dict, ``setattr``, a comment) is a setting the reader
cannot place: that option is unknown in every run of the repo.

Ceiling: an environment built or changed outside the repo (an installed
plugin's hook, a Flask extension, a framework this module does not know) is
not read. A run that shows only such a renderer keeps all four layouts, but
one that renders through a known environment and an unknown one is compiled
with the known one's settings. Upgrade path: read each template frame's
stack for the code that rendered it.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from repowise.core.code_origin import path_origin
from repowise.core.pyparse import parse_python

#: The two options, in :data:`Layout` order.
WHITESPACE_OPTIONS = ("trim_blocks", "lstrip_blocks")
#: ``(trim_blocks, lstrip_blocks)``.
Layout = tuple[bool, bool]
#: Per option its value, None where the code does not say it.
Partial = tuple[bool | None, bool | None]
ALL_LAYOUTS: tuple[Layout, ...] = ((False, False), (True, False), (False, True), (True, True))

#: Jinja's environment classes; positional arguments 9 and 10 are the two options.
_ENVIRONMENTS = frozenset(
    {"Environment", "SandboxedEnvironment", "ImmutableSandboxedEnvironment", "NativeEnvironment"}
)
_POSITION = {"trim_blocks": 8, "lstrip_blocks": 9}
_UNKNOWN: Partial = (None, None)
#: What a file must hold to set up an environment without naming either option.
_SETUP_RE = re.compile(r"Environment|Jinja2Templates|jinja_options|\b(?:Flask|Quart)\(")
#: Framework modules that render through the app's Flask (or Quart)
#: environment, or through a ``Jinja2Templates`` one.
_FLASK_RENDER = ("flask/templating.py", "quart/templating.py")
_STARLETTE_RENDER = ("starlette/templating.py",)


@dataclass(frozen=True)
class JinjaSetup:
    """The Jinja whitespace settings a repo's Python writes (:func:`read_jinja_setup`)."""

    #: Per repo-relative file, each Jinja environment built there.
    environments: Mapping[str, tuple[Partial, ...]] = field(default_factory=dict)
    #: Each Jinja environment built in production code: any may be the one that
    #: rendered, whichever file the run's frames sit in.
    production_environments: tuple[Partial, ...] = ()
    #: Each ``Jinja2Templates`` built anywhere in the repo.
    starlette: tuple[Partial, ...] = ()
    #: Flask's (and Quart's) app environment.
    flask: Partial = (False, False)
    #: Options set somewhere the reader cannot tie to one environment.
    loose: frozenset[str] = frozenset()


def read_jinja_setup(
    sources: Mapping[str, str], origins: Mapping[str, str] | None = None
) -> JinjaSetup:
    """The settings in *sources*: repo-relative path to Python source, with
    each file's ``code_origin`` in *origins* (:func:`path_origin` without).

    An environment is read wherever it is built. A Flask setting reads as
    unknown where it may or may not hold in a run: outside production code
    (a test's fixture), under an ``if``, ``try`` or loop, in a repo that
    builds more than one Flask app, or in a file that does not import Flask
    or builds a Jinja environment of its own (its ``jinja_env`` may be that one)."""
    files = {
        path: (found, ((origins or {}).get(path) or path_origin(path)) == "production")
        for path, text in sorted(sources.items())
        if (found := _read_file(text)) is not None
    }
    flask = [
        setting
        for found, in_production in files.values()
        if _is_flask_file(found, in_production)
        for setting in found.flask
    ]
    loose = {option for found, _ in files.values() for option in found.unplaced} | {
        option
        for found, in_production in files.values()
        if not _is_flask_file(found, in_production)
        for setting in found.flask
        for option in setting
    }
    merged = _merged(flask)
    if sum(found.apps for found, in_production in files.values() if in_production) > 1:
        # Which app ran is not known: a setting for one may not be the other's.
        merged = _unset(merged, flask)
    return JinjaSetup(
        {
            path: tuple(found.environments)
            for path, (found, _) in files.items()
            if found.environments
        },
        tuple(
            e
            for found, in_production in files.values()
            if in_production
            for e in found.environments
        ),
        tuple(s for found, _ in files.values() for s in found.starlette),
        merged,
        frozenset(loose),
    )


def _is_flask_file(found: _FileReader, in_production: bool) -> bool:
    """Whether a file's Flask settings are the app's: production code that
    imports Flask and builds no Jinja environment its ``jinja_env`` may be."""
    return in_production and found.imports_flask and not found.environments


def _read_file(text: str) -> _FileReader | None:
    """One file's settings, or None when it holds none."""
    mentions = {o: len(re.findall(rf"\b{o}\b", text)) for o in WHITESPACE_OPTIONS}
    if not any(mentions.values()) and _SETUP_RE.search(text) is None:
        return None
    try:
        tree = parse_python(text)
    except (SyntaxError, ValueError):
        found = _FileReader(text, frozenset())
        found.unplaced = {o for o, n in mentions.items() if n}
        return found
    found = _FileReader(text, _aliases(tree))
    found.visit(tree)
    found.unplaced = {o for o, n in mentions.items() if n > found.placed[o]}
    return found


def run_layouts(
    setup: JinjaSetup | None, frame_paths: Iterable[str], repo_paths: Iterable[str]
) -> tuple[Layout, ...]:
    """The layouts a run's templates may have compiled to: those of the
    environments the run shows rendering. *frame_paths* are its frames'
    paths (``/``-separated), *repo_paths* the repo-relative ones among them.
    All four when the run shows no environment the repo's code describes."""
    if setup is None:
        return ALL_LAYOUTS
    shown = _shown(setup, tuple(frame_paths), repo_paths)
    if not shown:
        return ALL_LAYOUTS
    # A frame in one file does not say its environment rendered the template:
    # any production one may have.
    shown.extend(setup.production_environments)
    layouts: set[Layout] = set()
    for setting in shown:
        trim, lstrip = (
            None if option in setup.loose else value
            for option, value in zip(WHITESPACE_OPTIONS, setting, strict=True)
        )
        layouts.update(
            (t, s)
            for t in ((False, True) if trim is None else (trim,))
            for s in ((False, True) if lstrip is None else (lstrip,))
        )
    return tuple(layout for layout in ALL_LAYOUTS if layout in layouts)


def _shown(setup: JinjaSetup, paths: tuple[str, ...], repo_paths: Iterable[str]) -> list[Partial]:
    """The environments a run's frames show rendering."""
    shown: list[Partial] = []
    if any(_names(p, _FLASK_RENDER) for p in paths):
        shown.append(setup.flask)
    if any(_names(p, _STARLETTE_RENDER) for p in paths):
        shown.extend(setup.starlette or (_UNKNOWN,))
    for rel in sorted(set(repo_paths)):
        shown.extend(setup.environments.get(rel, ()))
    return shown


def _names(path: str, modules: tuple[str, ...]) -> bool:
    """Whether *path* is one of *modules* (a package path), absolute or relative."""
    return any(path == m or path.endswith("/" + m) for m in modules)


def _merged(settings: list[dict[str, bool | None]]) -> Partial:
    """Flask's environment from every setting written for it: an option set
    one literal way everywhere is that value, never set is off, else unknown."""
    out: list[bool | None] = []
    for option in WHITESPACE_OPTIONS:
        values = {s[option] for s in settings if option in s}
        out.append(False if not values else (values.pop() if len(values) == 1 else None))
    return out[0], out[1]


def _unset(merged: Partial, settings: list[dict[str, bool | None]]) -> Partial:
    """*merged* with every option some setting names read as unknown."""
    named = {option for setting in settings for option in setting}
    trim, lstrip = (
        None if option in named else value
        for option, value in zip(WHITESPACE_OPTIONS, merged, strict=True)
    )
    return trim, lstrip


def _aliases(tree: ast.Module) -> frozenset[str]:
    """The names a file imports Jinja's environment classes under."""
    return frozenset(
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("jinja2")
        for alias in node.names
        if alias.name in _ENVIRONMENTS
    )


def _literal(node: ast.expr) -> bool | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, bool) else None


def _is_options(node: ast.expr) -> bool:
    """``jinja_options`` or ``<x>.jinja_options``."""
    name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)
    return name == "jinja_options"


def _is_jinja_env(node: ast.expr) -> bool:
    """``jinja_env`` or ``<app>.jinja_env``: Flask's (and Quart's) app environment."""
    name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)
    return name == "jinja_env"


_ALL_UNKNOWN: dict[str, bool | None] = dict.fromkeys(WHITESPACE_OPTIONS)
_FLASK_IMPORT = re.compile(r"^[^\S\n]*(?:from|import)\s+(?:flask|quart)\b", re.MULTILINE)
_APPS = frozenset({"Flask", "Quart"})
#: Statements whose body may not run: a Flask setting inside one may not hold.
_BRANCHES = (ast.If, ast.IfExp, ast.Try, ast.For, ast.AsyncFor, ast.While, ast.Match, ast.TryStar)


class _FileReader(ast.NodeVisitor):
    """One file's settings, and per option how many of its mentions they account for."""

    def __init__(self, text: str, aliases: frozenset[str]) -> None:
        self.imports_jinja = "jinja2" in text
        self.imports_flask = _FLASK_IMPORT.search(text) is not None
        self.aliases = aliases
        #: Options the file names that no setting read accounts for.
        self.unplaced: set[str] = set()
        self.environments: list[Partial] = []
        self.starlette: list[Partial] = []
        #: Flask settings, each holding only the options it sets.
        self.flask: list[dict[str, bool | None]] = []
        self.placed = dict.fromkeys(WHITESPACE_OPTIONS, 0)
        #: ``Flask(...)`` and ``Quart(...)`` apps built.
        self.apps = 0
        self._branch = 0
        #: Per enclosing function, whether it builds an app (an app factory).
        self._functions: list[bool] = []

    def visit(self, node: ast.AST) -> None:
        branch = isinstance(node, _BRANCHES)
        function = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
        self._branch += branch
        if function:
            self._functions.append(
                any(isinstance(n, ast.Call) and _callee(n) in _APPS for n in ast.walk(node))
            )
        super().visit(node)
        if function:
            self._functions.pop()
        self._branch -= branch

    def _flask(self, setting: dict[str, bool | None]) -> None:
        """A Flask setting. One that may not hold reads as unknown: under a
        branch, or in a function that does not build the app (it may never be
        called); a class body and an app factory hold whenever the app is built."""
        holds = not self._branch and (not self._functions or self._functions[-1])
        self.flask.append(setting if holds else dict.fromkeys(setting))

    def visit_Call(self, node: ast.Call) -> None:
        func, name = node.func, _callee(node)
        if name in self.aliases or (self.imports_jinja and name in _ENVIRONMENTS):
            self.environments.append(self._built(node, positional=True))
        elif name == "Jinja2Templates":
            built = self._built(node, positional=False)
            self.starlette.append(_UNKNOWN if any(k.arg == "env" for k in node.keywords) else built)
        elif name == "update" and isinstance(func, ast.Attribute) and _is_options(func.value):
            self._flask(self._options_call(node))
        elif name in _APPS:
            self.apps += 1
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self._assigned(target, node.value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self._assigned(node.target, node.value)
        self.generic_visit(node)

    def _assigned(self, target: ast.expr, value: ast.expr) -> None:
        if _is_options(target):
            setting = self._options(value)
            if not _inherits(value):  # the new options replace Flask's: what they omit is off
                setting = {option: setting.get(option, False) for option in WHITESPACE_OPTIONS}
            self._flask(setting)
        elif (
            isinstance(target, ast.Attribute)
            and target.attr in WHITESPACE_OPTIONS
            and _is_jinja_env(target.value)
        ):
            self.placed[target.attr] += 1
            self._flask({target.attr: _literal(value)})

    def _built(self, node: ast.Call, *, positional: bool) -> Partial:
        """A constructed environment's two options; off when not given, unknown
        when not given beside a ``*args`` or ``**kwargs`` that may carry it."""
        values: dict[str, bool | None] = {}
        # After a ``*args`` no argument's position is known.
        known = not any(isinstance(a, ast.Starred) for a in node.args)
        for option, at in _POSITION.items():
            if positional and known and len(node.args) > at:
                values[option] = _literal(node.args[at])
        for keyword in node.keywords:
            if keyword.arg in WHITESPACE_OPTIONS:
                self.placed[keyword.arg] += 1
                values[keyword.arg] = _literal(keyword.value)
        missing = None if _splatted(node) else False
        trim, lstrip = (values.get(option, missing) for option in WHITESPACE_OPTIONS)
        return trim, lstrip

    def _options(self, value: ast.expr) -> dict[str, bool | None]:
        """A ``jinja_options`` value: a dict display or ``dict(...)`` call."""
        if isinstance(value, ast.Dict):
            return self._options_dict(value)
        if isinstance(value, ast.Call) and _callee(value) in ("dict", "ImmutableDict"):
            return self._options_call(value)
        return dict(_ALL_UNKNOWN)

    def _options_dict(self, node: ast.Dict) -> dict[str, bool | None]:
        values: dict[str, bool | None] = {}
        unknown = False
        for key, item in zip(node.keys, node.values, strict=True):
            if key is None:
                unknown = unknown or not _is_options(item)
            elif not isinstance(key, ast.Constant):  # a computed key may name either option
                unknown = True
            elif (option := key.value) in WHITESPACE_OPTIONS:
                self.placed[str(option)] += 1
                values[str(option)] = _literal(item)
        return dict(_ALL_UNKNOWN) if unknown else values

    def _options_call(self, node: ast.Call) -> dict[str, bool | None]:
        """``dict(...)``, ``ImmutableDict(...)`` or ``jinja_options.update(...)``."""
        values: dict[str, bool | None] = {}
        unknown = False
        for arg in node.args:
            if isinstance(arg, ast.Dict):
                inner = self._options_dict(arg)
                unknown = unknown or inner == _ALL_UNKNOWN
                values.update(inner)
            else:
                unknown = unknown or not _is_options(arg)
        for keyword in node.keywords:
            if keyword.arg is None:
                unknown = unknown or not _is_options(keyword.value)
            elif keyword.arg in WHITESPACE_OPTIONS:
                self.placed[keyword.arg] += 1
                values[keyword.arg] = _literal(keyword.value)
        return dict(_ALL_UNKNOWN) if unknown else values


def _inherits(value: ast.expr) -> bool:
    """Whether a ``jinja_options`` value keeps the options it extends (``**x.jinja_options``)."""
    if isinstance(value, ast.Dict):
        return any(
            k is None and _is_options(v) for k, v in zip(value.keys, value.values, strict=True)
        )
    if isinstance(value, ast.Call):
        return any(_is_options(a) for a in value.args) or any(
            k.arg is None and _is_options(k.value) for k in value.keywords
        )
    return False


def _callee(node: ast.Call) -> str:
    """The called name: ``f`` of ``f(...)`` and of ``x.f(...)``."""
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _splatted(node: ast.Call) -> bool:
    """Whether a call passes ``*args`` or ``**kwargs``: its options are then unknown."""
    return any(isinstance(a, ast.Starred) for a in node.args) or any(
        k.arg is None for k in node.keywords
    )
