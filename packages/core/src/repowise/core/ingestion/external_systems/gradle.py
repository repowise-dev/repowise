"""Read Gradle build scripts (Groovy and Kotlin DSL) for Maven coordinates.

A dependency is a call to a configuration (``implementation``,
``testRuntimeOnly``, ``kapt``, ...) whose arguments name a coordinate: a
``'group:artifact[:version]'`` string, a ``group:``/``name:`` map, a version
catalog accessor (``libs.foo.bar``, ``libs.bundles.x``) or ``kotlin("x")``.
Records carry the ``maven`` ecosystem and ``group:artifact`` names, the same
package store the ``pom.xml`` reader fills.

Skipped: ``project(':x')`` (a module of this build), ``platform(...)`` and
``enforcedPlatform(...)`` (a BOM, which Maven does not list as a dependency
either), and scripts under a root build-logic directory (``buildSrc``,
``build-logic``), whose dependencies are the build's own classpath.

Versions come from the coordinate, ``$name`` resolved through the literal
variables of the script and the root script, then the ``gradle.properties``
files from the script's directory up to the root, the
``gradle/libs.versions.toml`` catalog, or a ``dependency 'g:a:v'`` entry of
the dependency-management plugin in any script read here or under build logic.

:class:`DeclaredJvmVersions` reads the Java level and Spring versions a
project's build script declares, with their lines, against the same
``gradle.properties`` and catalog.

Ceiling: no Gradle runs, so a version a BOM or a plugin supplies (Spring Boot's
managed versions, the Kotlin plugin's stdlib) is left unset; ``constraints {}``
entries count as declarations; a Kotlin Multiplatform ``jvmTest { dependencies {
implementation(...) } }`` is told dev or not by its configuration name only, so
it reads as production; catalogs other than ``gradle/libs.versions.toml``
and coordinates built in code (``"$group:x"``) are not read. Upgrade path: read
Gradle's resolved ``gradle.lockfile`` or a build-scan export when one exists.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from repowise.core.config_text import load_toml

try:
    import tomllib  # type: ignore[import-not-found]
except ModuleNotFoundError:  # pragma: no cover — Python <3.11
    import tomli as tomllib  # type: ignore[no-redef]

from ...code_origin import _TOOLING_ROOT_DIRS
from ...fs_walk import PRUNED_DIRS, iter_glob
from ..declared_versions import DeclaredVersion, toml_key_line
from ..resolvers.jvm_gradle import _GRADLE_BLOCK_COMMENT_RE, _GRADLE_LINE_COMMENT_RE
from .base import ExternalSystemRecord
from .classifier import classify, display_name_for
from .io_kind import classify_io_kind

filenames: tuple[str, ...] = ("build.gradle", "build.gradle.kts", "libs.versions.toml")
version_inputs: tuple[str, ...] = ("gradle.properties",)
#: The manifest format. Records carry ``maven``: Gradle resolves Maven coordinates.
ecosystem: str = "gradle"
_RECORD_ECOSYSTEM = "maven"

_CATALOG = Path("gradle") / "libs.versions.toml"
#: Scripts that configure Gradle itself, not a project's dependencies.
_NOT_PROJECT_SCRIPTS = frozenset({"settings.gradle", "settings.gradle.kts", "init.gradle", "init.gradle.kts"})

_PRUNED = PRUNED_DIRS | {"build"}
_CONF_SUFFIXES = (
    "implementation",
    "api",
    "compileonlyapi",
    "compileonly",
    "runtimeonly",
    "annotationprocessor",
    "kapt",
    "ksp",
    "compile",
    "runtime",
)
_DEV_SUFFIXES = ("compileonly", "compileonlyapi", "annotationprocessor", "kapt", "ksp")
# Not ``runtime = '...'``: an assignment is no call.
_CALL_RE = re.compile(r"(?<![\w.$])([a-z][A-Za-z0-9]*)[ \t]*(\(|[ \t](?=[^\s=]))")
_STRING_RE = re.compile(r"""['"]([^'"\n]+)['"]""")
_COORD_RE = re.compile(r"^([\w.\-]+):([\w.\-]+)(?::([^:@]+))?(?::[\w.\-]+)?(?:@\w+)?$")
_MAP_RE = re.compile(
    r"""group\s*[:=]\s*['"]([^'"]+)['"]\s*,\s*name\s*[:=]\s*['"]([^'"]+)['"]"""
    r"""(?:\s*,\s*version\s*[:=]\s*['"]([^'"]+)['"])?"""
)
_ACCESSOR_RE = re.compile(r"(?<![\w.])libs\.([A-Za-z_][\w.]*)")
_KOTLIN_RE = re.compile(r"""(?<![\w.])kotlin\s*\(\s*['"]([\w.\-]+)['"]""")
# ``project.dependencies.enforcedPlatform(...)`` too, so a dot may precede.
_SKIPPED_CALL_RE = re.compile(r"(?<!\w)(?:project|platform|enforcedPlatform|files|fileTree)\s*\(")
_MANAGED_RE = re.compile(r"""(?<![\w.])dependency\s*\(?\s*['"]([\w.\-]+:[\w.\-]+:[^'"\s]+)['"]""")
_PROPERTY_REF_RE = re.compile(r"\$\{?(?:(?:rootProject|project)\.)?(?:ext\.)?([A-Za-z_][\w.]*)\}?")
# ``def v = '1.0'``, ``val v = "1.0"``, ``ext.v = '1.0'``, or ``v = '1.0'`` inside ``ext { }``.
_VARIABLE_RE = re.compile(
    r"""(?m)^[ \t]*(?:(?:def|val|String)[ \t]+|(?:(?:rootProject|project)\.)?ext\.)?"""
    r"""(\w+)(?:[ \t]*:[ \t]*String)?[ \t]*=[ \t]*['"]([^'"$\n]+)['"]"""
)


def is_script(path: Path) -> bool:
    """A Gradle script that may declare dependencies (``dependencies.gradle`` too)."""
    name = path.name
    return name.endswith((".gradle", ".gradle.kts")) and name not in _NOT_PROJECT_SCRIPTS


def _is_configuration(name: str) -> bool:
    """``implementation``, ``testImplementation``, ``kapt``: a suffix at a camelCase boundary."""
    low = name.lower()
    for suffix in _CONF_SUFFIXES:
        if low == suffix:
            return True
        if low.endswith(suffix) and name[-len(suffix)].isupper():
            return True
    return name == "developmentOnly"


def _is_dev(conf: str) -> bool:
    low = conf.lower()
    return (
        "test" in low
        or low.startswith("provided")
        or low == "developmentonly"
        or low.endswith(_DEV_SUFFIXES)
    )


def _strip_comments(text: str) -> str:
    return _GRADLE_LINE_COMMENT_RE.sub("", _GRADLE_BLOCK_COMMENT_RE.sub("", text))


def _scan(text: str, start: int, stop: str) -> int:
    """Index of the first *stop* character at nesting depth zero from *start*,
    outside string literals; ``len(text)`` when there is none. ``(`` nests."""
    depth, quote, i = 0, "", start
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch in stop and depth == 0:
            return i
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        i += 1
    return len(text)


def _close(text: str, start: int) -> int:
    """Index just past the parenthesis matching the one before *start*."""
    return min(_scan(text, start, ")") + 1, len(text))


def _without_skipped_calls(args: str) -> str:
    """*args* with every ``project(...)``, ``platform(...)`` and file call removed."""
    out, pos = [], 0
    for m in _SKIPPED_CALL_RE.finditer(args):
        if m.start() < pos:
            continue
        out.append(args[pos : m.start()])
        pos = _close(args, m.end())
    out.append(args[pos:])
    return "".join(out)


def _arguments(text: str, m: re.Match[str]) -> str:
    """The argument text of the configuration call *m*: the parenthesised list,
    or for Groovy's ``implementation 'x', 'y'`` the line and any comma-continued lines."""
    if m.group(2) == "(":
        return text[m.end() : _close(text, m.end()) - 1]
    end = m.end()
    while True:
        nl = text.find("\n", end)
        line_end = len(text) if nl == -1 else nl
        if not text[end:line_end].rstrip().endswith(",") or nl == -1:
            # A closure (``{ exclude ... }``) ends the arguments; ``${v}`` in a string does not.
            return text[m.end() : _scan(text[:line_end], m.end(), "{")]
        end = nl + 1


# -- version context ------------------------------------------------------------


def _catalog_text(repo_root: Path) -> tuple[str, dict]:
    """``gradle/libs.versions.toml``'s text and parsed tables; empty when absent or unreadable."""
    try:
        text = (repo_root / _CATALOG).read_text(encoding="utf-8")
        return text, load_toml(text, repo_root / _CATALOG)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return "", {}


def _version_of(raw: object) -> str | None:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):  # rich version: strictly / require / prefer
        for k in ("strictly", "require", "prefer"):
            if isinstance(raw.get(k), str):
                return raw[k]
    return None


def _version_ref(entry: dict) -> str | None:
    """The ``version.ref`` of a catalog entry, in either TOML spelling."""
    ref = entry.get("version.ref") or (
        entry["version"].get("ref") if isinstance(entry.get("version"), dict) else None
    )
    return ref if isinstance(ref, str) else None


def _catalog(repo_root: Path) -> tuple[dict[str, tuple[str, str | None]], dict[str, list[str]]]:
    """``gradle/libs.versions.toml`` as accessor path to ``(group:artifact, version)``,
    and bundle name to accessor paths. Keys use ``.`` for ``-``/``_``, case-folded."""
    _text, data = _catalog_text(repo_root)
    if not data:
        return {}, {}
    versions, declared, bundled = (
        table if isinstance(table := data.get(key), dict) else {}
        for key in ("versions", "libraries", "bundles")
    )
    version_of = _version_of

    libraries: dict[str, tuple[str, str | None]] = {}
    for alias, entry in declared.items():
        coord, version = None, None
        if isinstance(entry, str):
            m = _COORD_RE.match(entry)
            if m:
                coord, version = f"{m.group(1)}:{m.group(2)}", m.group(3)
        elif isinstance(entry, dict):
            module = entry.get("module")
            if isinstance(module, str) and ":" in module:
                coord = module
            elif isinstance(entry.get("group"), str) and isinstance(entry.get("name"), str):
                coord = f"{entry['group']}:{entry['name']}"
            ref = _version_ref(entry)
            version = version_of(versions.get(ref)) if ref else version_of(entry.get("version"))
        if coord:
            libraries[_accessor_key(alias)] = (coord, version)
    bundles = {
        _accessor_key(name): [_accessor_key(a) for a in members if isinstance(a, str)]
        for name, members in bundled.items()
        if isinstance(members, list)
    }
    return libraries, bundles


def _accessor_key(alias: str) -> str:
    return re.sub(r"[-_.]", ".", alias).casefold()


def _build_logic_scripts(repo_root: Path) -> list[Path]:
    out: list[Path] = []
    for child in repo_root.iterdir() if repo_root.is_dir() else ():
        if child.is_dir() and child.name.casefold() in _TOOLING_ROOT_DIRS:
            out.extend(
                p
                for p in iter_glob(child, ("*.gradle", "*.gradle.kts"), prune_dirs=_PRUNED)
                if is_script(p)
            )
    return out


def _is_build_logic(path: Path, repo_root: Path) -> bool:
    try:
        first = path.relative_to(repo_root).parts[0]
    except (ValueError, IndexError):
        return False
    return first.casefold() in _TOOLING_ROOT_DIRS


def _read(path: Path) -> str:
    try:
        return _strip_comments(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return ""


def _properties(directory: Path, repo_root: Path, cache: dict[Path, dict[str, str]]) -> dict[str, str]:
    """``gradle.properties`` values seen from *directory*: nearer files win."""
    if directory in cache:
        return cache[directory]
    parent = directory.parent
    inherited = (
        _properties(parent, repo_root, cache)
        if directory != repo_root and repo_root in directory.parents
        else {}
    )
    values = dict(inherited)
    try:
        text = (directory / version_inputs[0]).read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith(("#", "!")) and "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    cache[directory] = values
    return values


def _resolve_version(raw: str | None, props: dict[str, str]) -> str | None:
    if not raw:
        return None
    if "$" not in raw:
        return raw
    unresolved = False

    def sub(m: re.Match[str]) -> str:
        nonlocal unresolved
        value = props.get(m.group(1))
        if value is None:
            unresolved = True
            return m.group(0)
        return value

    resolved = _PROPERTY_REF_RE.sub(sub, raw)
    return None if unresolved else resolved


# -- the parser -----------------------------------------------------------------


def _declarations(
    text: str,
    libraries: dict[str, tuple[str, str | None]],
    bundles: dict[str, list[str]],
) -> list[tuple[str, str | None, str]]:
    """``(group:artifact, raw version, configuration)`` for each declaration in *text*."""
    found: list[tuple[str, str | None, str]] = []
    for m in _CALL_RE.finditer(text):
        conf = m.group(1)
        if not _is_configuration(conf):
            continue
        args = _without_skipped_calls(_arguments(text, m))
        for s in _STRING_RE.findall(args):
            coord = _COORD_RE.match(s.strip())
            if coord:
                found.append((f"{coord.group(1)}:{coord.group(2)}", coord.group(3), conf))
        for group, name, version in _MAP_RE.findall(args):
            found.append((f"{group}:{name}", version or None, conf))
        for name in _KOTLIN_RE.findall(args):
            found.append((f"org.jetbrains.kotlin:kotlin-{name}", None, conf))
        for path in _ACCESSOR_RE.findall(args):
            key = _accessor_key(path.removesuffix(".get"))
            if key.startswith("bundles."):
                aliases = bundles.get(key[len("bundles.") :], [])
            elif key.startswith(("plugins.", "versions.")):
                continue
            else:
                aliases = [key]
            for alias in aliases:
                if alias in libraries:
                    coord, version = libraries[alias]
                    found.append((coord, version, conf))
    return found


def parse_many(
    manifest_paths: list[Path] | tuple[Path, ...],
    repo_root: Path,
) -> list[ExternalSystemRecord]:
    """Declared dependencies of several Gradle scripts, read with one version context."""
    repo_root = Path(repo_root)
    scripts = [p for p in manifest_paths if is_script(p) and not _is_build_logic(p, repo_root)]
    if not scripts:
        return []
    libraries, bundles = _catalog(repo_root)
    texts = {p: _read(p) for p in scripts}
    managed: dict[str, str] = {}
    for text in [*texts.values(), *(_read(p) for p in _build_logic_scripts(repo_root))]:
        for coord in _MANAGED_RE.findall(text):
            group, artifact, version = coord.split(":", 2)
            managed.setdefault(f"{group}:{artifact}", version)

    props_cache: dict[Path, dict[str, str]] = {}
    root_variables = {
        name: value
        for script in _BUILD_SCRIPTS
        for name, value in _VARIABLE_RE.findall(_read(repo_root / script))
    }
    records: list[ExternalSystemRecord] = []
    for path, text in texts.items():
        declared_in = path.relative_to(repo_root).as_posix()
        props = (
            _properties(path.parent, repo_root, props_cache)
            | root_variables
            | dict(_VARIABLE_RE.findall(text))
        )
        by_coord: dict[str, tuple[str | None, list[str]]] = {}
        for coord, raw_version, conf in _declarations(text, libraries, bundles):
            version = _resolve_version(raw_version, props) or _resolve_version(
                managed.get(coord), props
            )
            prev_version, confs = by_coord.setdefault(coord, (version, []))
            confs.append(conf)
            if prev_version is None and version is not None:
                by_coord[coord] = (version, confs)
        for coord, (version, confs) in by_coord.items():
            artifact = coord.split(":", 1)[1]
            records.append(
                ExternalSystemRecord(
                    name=coord,
                    ecosystem=_RECORD_ECOSYSTEM,
                    declared_in=declared_in,
                    version=version,
                    display_name=display_name_for(artifact),
                    category=classify(artifact),
                    io_kind=classify_io_kind(artifact),
                    # Dev only when every configuration naming it is.
                    is_dev_dep=all(_is_dev(c) for c in confs),
                    extras={"configuration": ",".join(dict.fromkeys(confs))},
                )
            )
    return records


def parse(manifest_path: Path, repo_root: Path) -> list[ExternalSystemRecord]:
    """Declared dependencies of one Gradle script."""
    return parse_many([manifest_path], repo_root)


# -- declared JVM and Spring versions ---------------------------------------------

_SPRING_BOOT_PLUGIN = "org.springframework.boot"
_JAVA_LEVEL = r"""(?:JavaVersion\s*\.\s*(?:VERSION_([\d_]+)|toVersion\s*\(\s*['"]?([\d.]+)['"]?\s*\))|['"]?(\d[\d.]*)['"]?)"""
# Strongest first: a toolchain fixes the JDK; compatibility and jvmTarget set the bytecode level.
_JAVA_LEVEL_RES = (
    re.compile(
        r"""languageVersion\s*(?:=|\.set\s*\(|\.value\s*\()\s*JavaLanguageVersion\s*\.\s*of\s*\(\s*['"]?(\d+)"""
    ),
    # ``kotlin.jvmToolchain(17)`` and ``java.sourceCompatibility = ...`` too; Groovy may drop the ``=``.
    re.compile(r"(?<!\w)jvmToolchain\s*\(\s*(\d+)"),
    re.compile(rf"(?<!\w)targetCompatibility(?:\s*=|\s*\.set\s*\(|\s)\s*{_JAVA_LEVEL}"),
    re.compile(rf"(?<!\w)sourceCompatibility(?:\s*=|\s*\.set\s*\(|\s)\s*{_JAVA_LEVEL}"),
    re.compile(r"""jvmTarget\s*(?:=|\.set\s*\()\s*(?:JvmTarget\s*\.\s*JVM_([\d_]+)|['"]([\d.]+)['"])"""),
)
_BOOT_PLUGIN_RE = re.compile(
    r"""id\s*\(?\s*['"]org\.springframework\.boot['"]\s*\)?(?:\s*version\s*\(?\s*['"]([^'"]+)['"]\s*\)?)?"""
    r"""(\s*apply\s*\(?\s*false)?"""
    r"""|apply\s*\(?\s*plugin\s*[:=]\s*['"]org\.springframework\.boot['"]"""
)
_ALIAS_RE = re.compile(
    r"alias\s*\(\s*libs\.plugins\.([\w.]+?)(?:\.get\(\))?\s*\)(\s*apply\s*\(?\s*false)?"
)
# (framework id, coordinate prefix): the Boot Gradle plugin or BOM, the Framework BOM or a pinned core jar.
# The bool marks plugin evidence: only that sets the version of a plugin applied without one.
_FRAMEWORK_COORDS = (
    ("spring-boot", True, re.compile(r"""org\.springframework\.boot:spring-boot-gradle-plugin:([^'"\s]+)""")),
    ("spring-boot", False, re.compile(r"""org\.springframework\.boot:spring-boot-dependencies:([^'"\s]+)""")),
    (
        "spring-framework",
        False,
        re.compile(r"""org\.springframework:spring-(?:framework-bom|core|context):([^'"\s]+)"""),
    ),
)
_SUBPROJECTS_RE = re.compile(r"(?<![\w.])subprojects\s*\{")
_SETTINGS_SCRIPTS = ("settings.gradle.kts", "settings.gradle")
_BUILD_SCRIPTS = ("build.gradle.kts", "build.gradle")


def _line_preserving_text(path: Path) -> str:
    """*path* without comments, every line kept in place; ``""`` when unreadable."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    text = _GRADLE_BLOCK_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    return _GRADLE_LINE_COMMENT_RE.sub("", text)


def _without_subprojects(text: str) -> str:
    """*text* with each ``subprojects { ... }`` block blanked (newlines kept): it configures other projects."""
    out, pos = [], 0
    for m in _SUBPROJECTS_RE.finditer(text):
        if m.start() < pos:
            continue
        depth, end = 1, m.end()
        while end < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[end], 0)
            end += 1
        out.append(text[pos : m.start()])
        out.append("\n" * text.count("\n", m.start(), end))
        pos = end
    out.append(text[pos:])
    return "".join(out)


def _line(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _java_level(text: str, file: str) -> DeclaredVersion | None:
    for pattern in _JAVA_LEVEL_RES:
        if m := pattern.search(text):
            value = next(g for g in m.groups() if g)
            return DeclaredVersion("java", value.replace("_", "."), file, _line(text, m.start()))
    return None


@dataclass
class DeclaredJvmVersions:
    """The Java level and Spring versions Gradle build scripts declare, read against one repo's context.

    Java: a toolchain ``languageVersion`` or ``jvmToolchain(n)``, else
    ``targetCompatibility``, ``sourceCompatibility``, then Kotlin's
    ``jvmTarget``. Spring Boot: the ``org.springframework.boot`` plugin with
    a version, through a ``libs.plugins`` alias of ``gradle/libs.versions.toml``,
    or a ``spring-boot-gradle-plugin``/``spring-boot-dependencies``
    coordinate. A project that applies the plugin without a version gets the
    version the root build script or the settings script declares, which is
    where Gradle resolves it. ``$name`` reads ``gradle.properties``; a value
    left unresolved is dropped. Ceiling: ``allprojects``/``subprojects``
    blocks and convention plugins under build logic are not applied to a
    project, so a project configured only through them has no Java level.
    """

    repo_root: Path
    _props: dict[Path, dict[str, str]] = field(default_factory=dict)
    _plugins: dict[str, DeclaredVersion] | None = None
    _root_boot: DeclaredVersion | None = None
    _root_read: bool = False

    def read(self, project_dir: Path) -> tuple[DeclaredVersion | None, tuple[DeclaredVersion, ...]]:
        """The Java level and the framework versions of the project at *project_dir*."""
        java: DeclaredVersion | None = None
        frameworks: dict[str, DeclaredVersion] = {}
        applies_boot = False
        for name in _BUILD_SCRIPTS:
            path = project_dir / name
            text = _line_preserving_text(path)
            if not text:
                continue
            file = path.relative_to(self.repo_root).as_posix()
            java = java or _java_level(_without_subprojects(text), file)
            applies_boot |= self._frameworks(text, file, project_dir, frameworks)
        if applies_boot and "spring-boot" not in frameworks and (root := self._root_spring_boot()):
            frameworks["spring-boot"] = root
        return java, tuple(frameworks[key] for key in sorted(frameworks))

    def _frameworks(
        self,
        text: str,
        file: str,
        project_dir: Path,
        found: dict[str, DeclaredVersion],
        *,
        unapplied: bool = False,
    ) -> bool:
        """Add *text*'s Spring versions to *found*; whether it applies the Boot plugin.

        A plugin declared ``apply false`` only puts a version on the build's
        classpath, so it counts only with *unapplied*, the read of the version
        a project's versionless plugin takes; that read keeps plugin evidence
        only, never a BOM or dependency version.
        """
        props = _properties(project_dir, self.repo_root, self._props)
        applies, plugin_version = _boot_plugin(text, file, props, unapplied)
        if plugin_version is not None:
            found.setdefault("spring-boot", plugin_version)
        for m in _ALIAS_RE.finditer(text):
            plugin = self._catalog_plugins().get(_accessor_key(m.group(1)))
            if plugin is not None and (unapplied or not m.group(2)):
                applies = True
                found.setdefault("spring-boot", plugin)
        for fact_id, coordinate in _coordinate_versions(text, file, props, plugins_only=unapplied):
            found.setdefault(fact_id, coordinate)
        return applies

    def _catalog_plugins(self) -> dict[str, DeclaredVersion]:
        """The catalog's ``[plugins]`` entries for Spring Boot, by accessor key, with their versions."""
        if self._plugins is None:
            self._plugins = _catalog_boot_plugins(self.repo_root)
        return self._plugins

    def _root_spring_boot(self) -> DeclaredVersion | None:
        """The Boot plugin version the root build script or the settings script declares."""
        if not self._root_read:
            self._root_read = True
            found: dict[str, DeclaredVersion] = {}
            for name in (*_BUILD_SCRIPTS, *_SETTINGS_SCRIPTS):
                path = self.repo_root / name
                if text := _line_preserving_text(path):
                    self._frameworks(text, name, self.repo_root, found, unapplied=True)
            self._root_boot = found.get("spring-boot")
        return self._root_boot


def _boot_plugin(
    text: str, file: str, props: dict[str, str], unapplied: bool
) -> tuple[bool, DeclaredVersion | None]:
    """Whether *text* applies the Boot plugin by id, and the first version it gives it."""
    applies, found = False, None
    for m in _BOOT_PLUGIN_RE.finditer(text):
        if m.group(2) and not unapplied:
            continue
        applies = True
        if found is None and m.group(1) and (version := _resolve_version(m.group(1), props)):
            found = DeclaredVersion("spring-boot", version, file, _line(text, m.start()))
    return applies, found


def _coordinate_versions(
    text: str, file: str, props: dict[str, str], *, plugins_only: bool = False
) -> list[tuple[str, DeclaredVersion]]:
    """The first resolvable Spring coordinate version per pattern in *text*, plugin ones first."""
    out: list[tuple[str, DeclaredVersion]] = []
    for fact_id, is_plugin, pattern in _FRAMEWORK_COORDS:
        if plugins_only and not is_plugin:
            continue
        for m in pattern.finditer(text):
            if version := _resolve_version(m.group(1), props):
                out.append((fact_id, DeclaredVersion(fact_id, version, file, _line(text, m.start()))))
                break
    return out


def _catalog_boot_plugins(repo_root: Path) -> dict[str, DeclaredVersion]:
    """Each catalog ``[plugins]`` alias for Spring Boot, by accessor key, with its version and line."""
    text, data = _catalog_text(repo_root)
    plugins = data.get("plugins") if isinstance(data.get("plugins"), dict) else {}
    versions = data.get("versions") if isinstance(data.get("versions"), dict) else {}
    out: dict[str, DeclaredVersion] = {}
    for alias, entry in plugins.items():
        plugin_id, version, line = _catalog_plugin(text, alias, entry, versions)
        if plugin_id == _SPRING_BOOT_PLUGIN and version:
            out[_accessor_key(alias)] = DeclaredVersion("spring-boot", version, _CATALOG.as_posix(), line)
    return out


def _catalog_plugin(text: str, alias: str, entry: object, versions: dict) -> tuple[str, str | None, int]:
    """``(plugin id, version, line)`` of one catalog plugin entry; an empty id when it names none."""
    if isinstance(entry, str):
        plugin_id, _, version = entry.partition(":")
        return plugin_id, version or None, toml_key_line(text, "plugins", alias)
    if not (isinstance(entry, dict) and isinstance(entry.get("id"), str)):
        return "", None, 0
    if ref := _version_ref(entry):
        return entry["id"], _version_of(versions.get(ref)), toml_key_line(text, "versions", ref)
    return entry["id"], _version_of(entry.get("version")), toml_key_line(text, "plugins", alias)
