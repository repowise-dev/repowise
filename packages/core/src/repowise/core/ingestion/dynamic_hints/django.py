from __future__ import annotations

import ast
import re
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from repowise.core.pyparse import parse_python

from ..type_names import bare_type_name
from .base import DynamicEdge, DynamicHintExtractor

#: Reads a module's syntax tree and returns the class names Django uses there.
UsedNames = Callable[[ast.Module], set[str]]


def _last_segment(node: ast.expr) -> str:
    """``AppConfig`` for ``AppConfig``, ``apps.AppConfig`` and ``admin.register(...)``."""
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Subscript):  # ``ModelAdmin[Profile]``
        node = node.value
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _app_config_classes(tree: ast.Module) -> set[str]:
    """The ``AppConfig`` subclasses, which the app registry instantiates."""
    return {
        node.name
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        and any(_last_segment(base) == "AppConfig" for base in node.bases)
    }


def _names_passed_to_register(tree: ast.Module) -> set[str]:
    """Names given as an admin class to ``site.register(Model, Admin)``."""
    return {
        arg.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _last_segment(node.func) == "register"
        for arg in node.args[1:]
        if isinstance(arg, ast.Name)
    }


def _registered_admin_classes(tree: ast.Module) -> set[str]:
    """Admin classes registered by ``@admin.register`` or ``site.register``,
    and the classes nested in them (``Media``), which the admin reads."""
    passed = _names_passed_to_register(tree)
    registered = [
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        and (node.name in passed or any(_last_segment(d) == "register" for d in node.decorator_list))
    ]
    return {node.name for node in registered} | {
        inner.name for node in registered for inner in node.body if isinstance(inner, ast.ClassDef)
    }


#: Modules Django loads from every installed app by convention, as paths
#: inside the app package (``*`` is one module name). No source file imports
#: them: the app registry imports ``apps`` and ``models``, the admin
#: autodiscovers ``admin``, the template engine loads every ``templatetags``
#: library and ``manage.py`` finds each ``management/commands`` module whose
#: name does not start with ``_``. Where Django also uses classes of the
#: module, the second item names them, so only those count as used and a dead
#: helper beside them is still reported. ``signals``, ``urls`` and ``views``
#: are not here: Django never loads those by name, an app imports them itself.
_APP_CONVENTION_MODULES: tuple[tuple[str, UsedNames | None], ...] = (
    ("apps.py", _app_config_classes),
    ("admin.py", _registered_admin_classes),
    ("models.py", None),
    ("templatetags/*.py", None),
    ("management/commands/[!_]*.py", None),
)


def _convention_match(rel_in_app: PurePosixPath) -> tuple[bool, UsedNames | None]:
    """Whether Django loads the app module at *rel_in_app*, and what names its used classes."""
    for pattern, used_names in _APP_CONVENTION_MODULES:
        # ``match`` anchors on the right only; equal depth anchors both ends.
        if len(rel_in_app.parts) == pattern.count("/") + 1 and rel_in_app.match(pattern):
            return True, used_names
    return False, None


def _used_names(path: Path, used_names: UsedNames | None) -> tuple[str, ...]:
    """The names *used_names* finds in the module at *path*, sorted; none if unreadable."""
    if used_names is None:
        return ()
    try:
        tree = parse_python(path.read_text(encoding="utf-8", errors="ignore"), filename=str(path))
    except (OSError, SyntaxError, ValueError):
        return ()
    return tuple(sorted(used_names(tree)))


def _app_to_path(app: str, repo_root: Path) -> str | None:
    """Attempt to resolve a dotted app name to an __init__.py under repo_root."""
    # Try direct directory: myapp/__init__.py
    direct = repo_root / app / "__init__.py"
    if direct.exists():
        return str(direct.relative_to(repo_root).as_posix())
    # Try dotted path: myapp.sub → myapp/sub/__init__.py
    dotted = app.replace(".", "/") + "/__init__.py"
    dotted_path = repo_root / dotted
    if dotted_path.exists():
        return str(dotted_path.relative_to(repo_root).as_posix())
    return None


def _module_to_path(module: str, repo_root: Path) -> str | None:
    """Attempt to resolve a dotted module string to a .py file under repo_root."""
    as_path = module.replace(".", "/")
    # Try as a .py file directly
    candidate = repo_root / (as_path + ".py")
    if candidate.exists():
        return str(candidate.relative_to(repo_root).as_posix())
    # Try as __init__.py inside a package
    candidate = repo_root / as_path / "__init__.py"
    if candidate.exists():
        return str(candidate.relative_to(repo_root).as_posix())
    return None


def _dotted_member(entry: str, repo_root: Path) -> tuple[str, str] | None:
    """The module a dotted path names and the member after it, or ``None``.

    ``app.middleware.TimingMiddleware`` names the class ``TimingMiddleware``
    in ``app/middleware.py``, and ``app.middleware`` alone names that module
    with no member. A third-party path
    (``django.middleware.security.SecurityMiddleware``) resolves to nothing,
    as before.
    """
    module = _module_to_path(entry, repo_root)
    if module is not None:
        return module, ""
    # Django names one member here, a class or a function, so the module is
    # the path without that last name. A path whose module is missing stays
    # unresolved rather than falling back to a parent package that never held
    # the member.
    member = bare_type_name(entry)
    if not member or member == entry:
        return None
    module = _module_to_path(entry[: len(entry) - len(member) - 1], repo_root)
    return (module, member) if module is not None else None


def _installed_app_init(entry: str, repo_root: Path) -> str | None:
    """The ``__init__.py`` of the app an ``INSTALLED_APPS`` entry names.

    An entry is an app package (``polls``) or an ``AppConfig`` path
    (``polls.apps.PollsConfig``), whose app is the package holding the module.
    """
    init = _app_to_path(entry, repo_root)
    if init is not None or "." not in entry:
        return init
    module_name = entry[: entry.rindex(".")]
    module = _module_to_path(module_name, repo_root)
    if module is None:
        return None
    module_path = PurePosixPath(module)
    if module_path.name != "__init__.py":
        app_dir = module_path.parent
    elif module_path.parent.name == "apps":
        # An ``apps`` package inside the app (``polls/apps/__init__.py``).
        app_dir = module_path.parent.parent
    else:
        # The config sits in the app's own ``__init__`` (``polls.PollsConfig``).
        return module
    package_init = (app_dir / "__init__.py").as_posix()
    return package_init if (repo_root / package_init).exists() else None


def _extract_string_list(node: ast.expr) -> list[str]:
    """String literals of a list or tuple, or of a sum of them (``BASE + [...]``)."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _extract_string_list(node.left) + _extract_string_list(node.right)
    results: list[str] = []
    if not isinstance(node, (ast.List, ast.Tuple)):
        return results
    for elt in node.elts:
        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
            results.append(elt.value)
    return results


def _extract_string_value(node: ast.expr) -> str | None:
    """Extract a string literal value from a node."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


_SETTINGS_NAMES = (
    "INSTALLED_APPS",
    "ROOT_URLCONF",
    "MIDDLEWARE",
    "AUTHENTICATION_BACKENDS",
    "TEMPLATES",
)
_INCLUDE_RE = re.compile(r"""include\(\s*['\"]([\w\.]+)['\"]""")


def settings_entries(tree: ast.Module) -> list[tuple[str, list[str]]]:
    """``(setting, strings)`` per assignment of a setting that names code, in order."""
    found: list[tuple[str, list[str]]] = []
    for node in ast.walk(tree):
        # ``INSTALLED_APPS += [...]`` extends the setting in place.
        if isinstance(node, (ast.Assign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            found += [
                (t.id, _setting_strings(t.id, node.value))
                for t in targets
                if isinstance(t, ast.Name) and t.id in _SETTINGS_NAMES
            ]
    return found


def _template_context_processors(node: ast.expr) -> list[str]:
    """The ``context_processors`` strings of a ``TEMPLATES`` setting.

    They sit in ``OPTIONS`` of a template backend entry, so the dicts are
    walked rather than the list itself.
    """
    results: list[str] = []
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Dict):
            continue
        for key, value in zip(sub.keys, sub.values, strict=False):
            if isinstance(key, ast.Constant) and key.value == "context_processors":
                results.extend(_extract_string_list(value))
    return results


def _setting_strings(name: str, value: ast.expr) -> list[str]:
    if name == "ROOT_URLCONF":
        module = _extract_string_value(value)
        return [module] if module else []
    if name == "TEMPLATES":
        return _template_context_processors(value)
    return _extract_string_list(value)


def edge_strings(path: str, blob: bytes) -> list | None:
    """What this extractor reads from *blob*, for comparing two versions of *path*.

    The code-naming settings of a settings file (as :meth:`_scan_settings`
    finds them), the ``include()`` targets of a ``urls.py``; ``None`` for a
    settings file that does not parse, which gets no edges.
    """
    p = PurePosixPath(path)
    if p.name == "urls.py":
        return sorted({m.group(1) for m in _INCLUDE_RE.finditer(blob.decode("utf-8", "ignore"))})
    if p.name != "settings.py" and not (p.parent.name == "settings" and p.suffix == ".py"):
        return []
    try:
        return settings_entries(parse_python(blob.decode("utf-8", "ignore")))
    except Exception:  # as in _scan_settings, which skips any file that will not parse
        return None


class DjangoDynamicHints(DynamicHintExtractor):
    name = "django_settings"

    def extract(self, repo_root: Path) -> list[DynamicEdge]:
        edges: list[DynamicEdge] = []
        edges.extend(self._scan_settings(repo_root))
        edges.extend(self._scan_urls(repo_root))
        return edges

    def _scan_settings(self, repo_root: Path) -> list[DynamicEdge]:
        edges: list[DynamicEdge] = []
        # Convention modules per app ``__init__``, shared by every settings
        # file that installs the app (``base.py``, ``dev.py``, ``prod.py``).
        app_modules: dict[str, list[tuple[str, tuple[str, ...]]]] = {}

        # Collect all settings files
        settings_files: list[Path] = list(self._rglob(repo_root, "settings.py"))
        for settings_dir in self._rglob(repo_root, "settings"):
            if settings_dir.is_dir():
                # Subtree query through _rglob, not a raw Path.glob: when the
                # shared snapshot is fed from the traverser's file list this
                # keeps gitignored files (local_settings.py) out of the scan.
                # The parent check preserves glob's single-level semantics.
                settings_files.extend(
                    p for p in self._rglob(settings_dir, "*.py") if p.parent == settings_dir
                )

        for settings_file in settings_files:
            try:
                source = settings_file.read_text(encoding="utf-8", errors="ignore")
                tree = parse_python(source, filename=str(settings_file))
            except Exception:
                continue

            try:
                rel_settings = settings_file.relative_to(repo_root).as_posix()
            except ValueError:
                continue

            for name, values in settings_entries(tree):
                if name == "INSTALLED_APPS":
                    for app in values:
                        edges.extend(
                            self._installed_app_edges(rel_settings, app, repo_root, app_modules)
                        )
                    continue
                # ROOT_URLCONF names a module; MIDDLEWARE,
                # AUTHENTICATION_BACKENDS and TEMPLATES name a module and a
                # member of it (a class or a context processor function).
                for entry in values:
                    if name == "ROOT_URLCONF":
                        resolved = _module_to_path(entry, repo_root)
                        if resolved:
                            edges.append(
                                DynamicEdge(
                                    source=rel_settings,
                                    target=resolved,
                                    edge_type="dynamic_imports",
                                    hint_source=self.name,
                                )
                            )
                        continue
                    found = _dotted_member(entry, repo_root)
                    if found is None:
                        continue
                    target, member = found
                    edges.append(
                        DynamicEdge(
                            source=rel_settings,
                            target=target,
                            edge_type="dynamic_uses" if member else "dynamic_imports",
                            hint_source=self.name,
                            imported_names=(member,) if member else (),
                        )
                    )

        return edges

    def _installed_app_edges(
        self,
        rel_settings: str,
        app: str,
        repo_root: Path,
        app_modules: dict[str, list[tuple[str, tuple[str, ...]]]],
    ) -> list[DynamicEdge]:
        """Edges from a settings file to an installed app and its convention modules.

        A module whose classes Django uses gets a ``dynamic_uses`` edge naming
        them; any other gets ``dynamic_imports``, which marks the module
        loaded and none of its symbols used.
        """
        init = _installed_app_init(app, repo_root)
        if init is None:
            return []
        if init not in app_modules:
            app_modules[init] = self._convention_modules(repo_root, init)
        return [
            DynamicEdge(
                source=rel_settings,
                target=target,
                edge_type="dynamic_uses" if names else "dynamic_imports",
                hint_source=self.name,
                imported_names=names,
            )
            for target, names in [(init, ()), *app_modules[init]]
        ]

    def _convention_modules(
        self, repo_root: Path, app_init: str
    ) -> list[tuple[str, tuple[str, ...]]]:
        """The modules under an app that Django loads by convention, with the names it uses."""
        app_dir = repo_root / PurePosixPath(app_init).parent
        found: list[tuple[str, tuple[str, ...]]] = []
        # Through ``_rglob`` so a file the index excludes gets no edge.
        for path in self._rglob(app_dir, "*.py"):
            # A package ``__init__`` is reached through its package already.
            if path.name == "__init__.py":
                continue
            rel_in_app = PurePosixPath(path.relative_to(app_dir).as_posix())
            loaded, used_names = _convention_match(rel_in_app)
            if loaded:
                rel = path.relative_to(repo_root).as_posix()
                found.append((rel, _used_names(path, used_names)))
        return found

    def _scan_urls(self, repo_root: Path) -> list[DynamicEdge]:
        edges: list[DynamicEdge] = []

        for urls_file in self._rglob(repo_root, "urls.py"):
            try:
                source = urls_file.read_text(encoding="utf-8", errors="ignore")
                rel_urls = urls_file.relative_to(repo_root).as_posix()
            except Exception:
                continue

            for match in _INCLUDE_RE.finditer(source):
                module = match.group(1)
                resolved = _module_to_path(module, repo_root)
                if resolved:
                    edges.append(
                        DynamicEdge(
                            source=rel_urls,
                            target=resolved,
                            edge_type="url_route",
                            hint_source=self.name,
                        )
                    )

        return edges
