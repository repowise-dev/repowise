"""JVM workspace index — unified package model for Java + Kotlin.

Groups ``.java`` and ``.kt`` files by their JVM package declaration,
building a single lookup surface consumed by both the Java and Kotlin
import resolvers, the call resolver (same-package implicit access), and
the dead-code analyzer (package-aware reachability).

The index is the JVM analogue of :class:`GoPackageIndex` (Go),
:class:`DotNetProjectIndex` (C#), and :class:`CargoWorkspaceIndex`
(Rust). Built once per resolver run via :func:`get_or_build_jvm_index`
and cached on the context.
"""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import structlog

from repowise.core.fs_walk import glob_via
from repowise.core.ingestion.source_mask import drop_jvm_comments
from repowise.core.ingestion.source_text import decode_source
from repowise.core.ingestion.symbol_identity import make_symbol_id

if TYPE_CHECKING:
    from .context import ResolverContext

log = structlog.get_logger(__name__)

_PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)", re.MULTILINE)
# Compound kinds (``enum class`` / ``annotation class`` — Kotlin) must come
# before their single-keyword prefixes in the alternation, otherwise the
# bare ``enum`` / ``annotation`` branch matches first and captures the
# literal word "class" as the type name. ``trait`` and the ``case`` /
# ``implicit`` modifiers cover Scala's type declarations, ``expect`` and
# ``actual`` Kotlin Multiplatform's, whose ``actual`` is often a ``typealias``.
# An annotation may stand before or between the modifiers. ``static`` is left out: it
# marks a nested type.
_ANNOTATION = r'@[\w.:]+(?:\((?:[^()"]|"(?:\\.|[^"\\])*"|\([^()]*\))*\))?\s+'
_TOP_LEVEL_TYPE_RE = re.compile(
    rf"^\s*(?:{_ANNOTATION}|(?:public|private|protected)(?:\[\w+\])?\s+|internal\s+|abstract\s+"
    r"|final\s+|strictfp\s+|sealed\s+|non-sealed\s+|open\s+|data\s+|value\s+|inline\s+"
    r"|case\s+|implicit\s+|expect\s+|actual\s+)*"
    r"(?:annotation\s+class|enum\s+class|fun\s+interface|@interface|class|interface|trait|enum"
    r"|object|record|annotation|typealias)\s+(\w+)",
    re.MULTILINE,
)
_JVM_EXTENSIONS = frozenset({".java", ".kt", ".scala"})

# Kotlin top-level callables (``fun`` / ``val`` / ``var`` / ``const val``),
# including extension forms. A Kotlin import can name one directly
# (``import com.acme.util.shout``), and the declaring file rarely shares the
# name (``StringUtils.kt``), so the type scan above never sees it.
#
# "Top level" is approximated by column 0: the match is anchored at the start
# of the line with no leading indentation, which excludes members of a class
# body and local declarations. It is a line scan, not a parse, so a column-0
# declaration inside a raw string or an unindented class body is a (rare)
# false positive.
_KT_TOP_LEVEL_CALLABLE_RE = re.compile(
    r"^(?P<mods>(?:(?:@\w+(?:\([^)\n]*\))?|public|internal|private|protected"
    r"|inline|infix|operator|tailrec|suspend|external|expect|actual|const"
    r"|lateinit|override|open|final|abstract)[ \t]+)*)"
    r"(?P<kw>fun|val|var)[ \t]+(?P<rest>[^\n]*)",
    re.MULTILINE,
)
_KT_GENERIC_RE = re.compile(r"<[^<>]*>")
_KT_TRAILING_IDENT_RE = re.compile(r"(\w+)\s*$")
_KT_KEYWORD_ONLY_RE = re.compile(r"^(?:interface)\b")


def _kotlin_top_level_callables(text: str) -> tuple[str, ...]:
    """Names of non-private top-level ``fun`` / ``val`` / ``var`` in Kotlin text.

    Extension declarations yield the member name, not the receiver:
    ``fun <T : Any> Mono<T>.captureMetrics(`` -> ``captureMetrics`` and
    ``val String.shout: String`` -> ``shout``. ``private`` declarations are
    file-local and cannot be imported, so they are skipped.
    """
    names: list[str] = []
    for m in _KT_TOP_LEVEL_CALLABLE_RE.finditer(text):
        if re.search(r"\bprivate\b", m.group("mods")):
            continue
        rest = m.group("rest")
        if m.group("kw") == "fun" and _KT_KEYWORD_ONLY_RE.match(rest):
            continue  # ``fun interface Foo`` declares a type, not a function
        # Drop generic argument lists (innermost first) so ``<T : Any>`` and
        # ``Map<String, List<Int>>`` receivers cannot hide the name.
        prev = None
        while prev != rest:
            prev = rest
            rest = _KT_GENERIC_RE.sub("", rest)
        if m.group("kw") == "fun":
            head = rest.split("(", 1)[0]
        else:
            head = re.split(r":|=|\bby\b", rest, maxsplit=1)[0]
        ident = _KT_TRAILING_IDENT_RE.search(head)
        if ident:
            names.append(ident.group(1))
    return tuple(names)

# Chained Scala package clauses (``package org.example`` then ``package
# tools`` → org.example.tools) are scanned line-wise from the top of the
# file; ``package object foo`` is a definition, not a clause.
_SCALA_PACKAGE_LINE_RE = re.compile(r"package\s+(?!object\b)([\w.]+)")

# JDK / Kotlin-stdlib namespaces never resolve to repo files and produce
# no node at all. Each prefix carries its trailing dot so matching stays
# segment-aware (``javautil.Foo`` must not match ``java.``).
_JAVA_STDLIB_PREFIXES = ("java.", "javax.", "jdk.")
_KOTLIN_STDLIB_PREFIXES = ("kotlin.",)

# Well-known external library namespaces: a real dependency (an external
# node is wanted), but short-circuited before the stem/directory fallbacks
# so e.g. ``jakarta.servlet.Filter`` can never false-match a repo-local
# ``Filter.java``. Unlike stdlib these only apply AFTER exact workspace
# lookup fails — a repo can legitimately contain these namespaces (the
# library's own source tree).
_JAVA_EXTERNAL_PREFIXES = ("jakarta.", "android.", "androidx.")
_KOTLIN_EXTERNAL_PREFIXES = ("kotlinx.",)


def classify_jvm_import(module_path: str, *, kotlin: bool = False) -> str | None:
    """Classify an import path as ``"stdlib"`` (drop — no node),
    ``"external"`` (external node, skip fuzzy local fallbacks), or
    ``None`` (may be repo-local)."""
    if module_path.startswith(_JAVA_STDLIB_PREFIXES):
        return "stdlib"
    if kotlin and module_path.startswith(_KOTLIN_STDLIB_PREFIXES):
        return "stdlib"
    if module_path.startswith(_JAVA_EXTERNAL_PREFIXES):
        return "external"
    if kotlin and module_path.startswith(_KOTLIN_EXTERNAL_PREFIXES):
        return "external"
    return None

# Standard-library packages that should never produce import edges
_JAVA_LANG_PACKAGES = frozenset({
    "java.lang",
    "java.lang.annotation",
    "java.lang.invoke",
    "java.lang.reflect",
})

# Types automatically imported via java.lang.*
_JAVA_LANG_TYPES = frozenset({
    "String", "Object", "Class", "System", "Math",
    "Integer", "Long", "Double", "Float", "Boolean", "Character", "Byte", "Short",
    "Number", "Void",
    "Thread", "Runnable", "Process", "ProcessBuilder", "Runtime",
    "Throwable", "Exception", "RuntimeException", "Error",
    "IllegalArgumentException", "IllegalStateException", "NullPointerException",
    "UnsupportedOperationException", "IndexOutOfBoundsException",
    "ClassCastException", "ArithmeticException", "SecurityException",
    "ClassNotFoundException", "InterruptedException", "CloneNotSupportedException",
    "StringBuilder", "StringBuffer", "StringIndexOutOfBoundsException",
    "Enum", "Record", "Comparable", "Iterable", "AutoCloseable", "Cloneable",
    "Override", "Deprecated", "SuppressWarnings", "FunctionalInterface", "SafeVarargs",
})

# Every public top-level type of ``java.lang`` from Java 8 to 21, which a Java
# file names without an import. ``_JAVA_LANG_TYPES`` above is the subset the
# graph's same-package pass skips; widening that one would move edges.
JAVA_LANG_IMPLICIT_TYPES = _JAVA_LANG_TYPES | frozenset({
    "Appendable", "CharSequence", "Readable", "ClassLoader", "ClassValue", "Compiler",
    "InheritableThreadLocal", "Module", "ModuleLayer", "Package", "ProcessHandle",
    "RuntimePermission", "SecurityManager", "StackTraceElement", "StackWalker",
    "StrictMath", "ThreadGroup", "ThreadLocal",
    "ArrayIndexOutOfBoundsException", "ArrayStoreException",
    "EnumConstantNotPresentException", "IllegalAccessException", "IllegalCallerException",
    "IllegalMonitorStateException", "IllegalThreadStateException", "InstantiationException",
    "LayerInstantiationException", "MatchException", "NegativeArraySizeException",
    "NoSuchFieldException", "NoSuchMethodException", "NumberFormatException",
    "ReflectiveOperationException", "TypeNotPresentException", "WrongThreadException",
    "AbstractMethodError", "AssertionError", "BootstrapMethodError", "ClassCircularityError",
    "ClassFormatError", "ExceptionInInitializerError", "IllegalAccessError",
    "IncompatibleClassChangeError", "InstantiationError", "InternalError", "LinkageError",
    "NoClassDefFoundError", "NoSuchFieldError", "NoSuchMethodError", "OutOfMemoryError",
    "StackOverflowError", "ThreadDeath", "UnknownError", "UnsatisfiedLinkError",
    "UnsupportedClassVersionError", "VerifyError", "VirtualMachineError",
})


@dataclass(frozen=True)
class JvmPackage:
    """A single JVM package — a directory of ``.java`` + ``.kt`` sibling files."""

    fqn: str
    files: tuple[str, ...]
    exported_top_level: dict[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass
class JvmWorkspaceIndex:
    """Repo-scoped view of every local JVM package."""

    packages: dict[str, JvmPackage] = field(default_factory=dict)
    """Keyed by fully-qualified package name."""

    file_to_package: dict[str, str] = field(default_factory=dict)
    """Maps repo-relative file path → package FQN."""

    fqn_to_files: dict[str, list[str]] = field(default_factory=dict)
    """Maps a fully-qualified class (or Kotlin top-level function/property) name → defining file(s)."""

    services: dict[str, tuple[str, ...]] = field(default_factory=dict)
    """META-INF/services/<Iface> → impl FQNs (for Phase 3/4 reachability)."""

    autoconfig_imports: dict[str, tuple[str, ...]] = field(default_factory=dict)
    """Spring Boot autoconfig import files → listed FQNs (for Phase 3/4)."""

    jpms_exports: dict[str, frozenset[str]] = field(default_factory=dict)
    """Module dir → frozenset of exported package FQNs (from module-info.java)."""

    def files_for_package(self, fqn: str) -> tuple[str, ...]:
        """Return all files in the package."""
        pkg = self.packages.get(fqn)
        return pkg.files if pkg else ()

    def files_for_fqn(self, fqn: str) -> tuple[str, ...]:
        """Resolve a fully-qualified name to its defining file(s)."""
        direct = self.fqn_to_files.get(fqn)
        if direct:
            return tuple(direct)

        # Fall back: split into package + type name, search package files
        if "." not in fqn:
            return ()
        package, type_name = fqn.rsplit(".", 1)
        pkg = self.packages.get(package)
        if pkg is None:
            return ()
        files = pkg.exported_top_level.get(type_name)
        return files if files else ()

    def files_for_member_fqn(self, fqn: str) -> tuple[str, ...]:
        """Resolve an import whose tail is a *member*, not a type.

        Kotlin member imports (``import okio.ByteString.Companion.encodeUtf8``)
        and Java static-member imports (``import static com.foo.Bar.CONSTANT``)
        name a function/constant inside a type. Strip trailing segments until
        the prefix resolves as a type FQN — ``…ByteString.Companion.encodeUtf8``
        → ``…ByteString.Companion`` → ``…ByteString`` (hit). At least
        ``package.Type`` (two segments) must remain.
        """
        parts = fqn.split(".")
        while len(parts) > 2:
            parts = parts[:-1]
            files = self.files_for_fqn(".".join(parts))
            if files:
                return files
        return ()

    def type_id_in_package(self, package: str, *path: str) -> str:
        """The symbol id of the type *path* (``"Outer", "In"``) of *package*, ``""``
        unless one file declares its top-level type. Ceiling: a type or a ``package``
        line in a text block reads as a declaration."""
        files = self.files_for_fqn(f"{package}.{path[0]}")
        return make_symbol_id(files[0], *path) if len(files) == 1 else ""

    def file_in_package_by_stem(self, pkg_fqn: str, name: str) -> str | None:
        """Match a simple name against the files of one package only.

        The name-only fallback in the import resolvers searched the whole
        repo, so a third-party ``com.google.common.cache.CacheStats`` bound to
        any file called ``CacheStats``. The package the import names is the
        only local evidence for a file, so the search is scoped to it. A
        Kotlin top-level function, whose file the type scan records no type
        for, still resolves — its package matches.
        """
        pkg = self.packages.get(pkg_fqn)
        if pkg is None:
            return None
        target = name.lower()
        for path in pkg.files:
            if PurePosixPath(path).stem.lower() == target:
                return path
        return None

    def wildcard_expand(self, pkg_fqn: str) -> tuple[str, ...]:
        """Expand ``import pkg.*`` → all files in the package."""
        return self.files_for_package(pkg_fqn)

    def static_wildcard_expand(self, type_fqn: str) -> tuple[str, ...]:
        """Expand ``import static pkg.Type.*`` → file(s) defining Type."""
        return self.files_for_fqn(type_fqn)

    def package_for_file(self, file_path: str) -> str | None:
        """Return the package FQN for a file, or None."""
        return self.file_to_package.get(file_path)

    def same_package_files(self, file_path: str, among: tuple[str, ...] = ()) -> tuple[str, ...]:
        """Return all sibling files in the same package (excluding the file itself).

        A file of no package gets the files of *among* in its directory."""
        pkg_fqn = self.file_to_package.get(file_path)
        if not pkg_fqn:
            here = PurePosixPath(file_path).parent
            return tuple(f for f in among if f != file_path and PurePosixPath(f).parent == here)
        pkg = self.packages.get(pkg_fqn)
        if not pkg:
            return ()
        return tuple(f for f in pkg.files if f != file_path)

    def is_java_lang(self, import_path: str) -> bool:
        """Return True if the import is a java.lang.* builtin."""
        if import_path.startswith("java.lang."):
            remainder = import_path[len("java.lang."):]
            if "." not in remainder:
                return True
            # java.lang.annotation.*, java.lang.reflect.*, etc.
            pkg = import_path.rsplit(".", 1)[0]
            return pkg in _JAVA_LANG_PACKAGES
        # Unqualified types in java.lang
        parts = import_path.split(".")
        return bool(len(parts) == 1 and parts[0] in _JAVA_LANG_TYPES)


def _scan_jvm_text(abs_path: str, text: str) -> tuple[str, tuple[str, ...]]:
    """Return (package_fqn, top_level_names) from already-read text.

    ``top_level_names`` are the file's top-level type names and, for Kotlin
    files, its non-private top-level ``fun`` / ``val`` / ``var`` names too —
    both are importable by ``package.name``. Cheap line scan — no AST.
    """
    text = drop_jvm_comments(text)
    if abs_path.endswith(".scala"):
        package = _scala_package(text)
    else:
        pkg_match = _PACKAGE_RE.search(text)
        package = pkg_match.group(1) if pkg_match else ""

    names = [m.group(1) for m in _TOP_LEVEL_TYPE_RE.finditer(text)]
    if abs_path.endswith((".kt", ".kts")):
        # Types stay first and keep their duplicates (the same-package pass
        # reads a repeated name as ambiguous); callables are appended once and
        # only when not already recorded, so ``fun Foo()`` beside
        # ``class Foo`` adds no second entry for the file.
        seen = set(names)
        for name in _kotlin_top_level_callables(text):
            if name not in seen:
                seen.add(name)
                names.append(name)
    return package, tuple(names)


@lru_cache(maxsize=16384)
def _scan_jvm_file(abs_path: str) -> tuple[str, tuple[str, ...]]:
    """:func:`_scan_jvm_text` for a file the source map did not have."""
    try:
        text = Path(abs_path).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return "", ()
    return _scan_jvm_text(abs_path, text)


def _scala_package(text: str) -> str:
    """Join chained Scala package clauses from the top of the file.

    ``package org.example`` followed by ``package tools`` nests —
    the file's package is ``org.example.tools``. Scanning stops at the
    first non-package code line so a ``package`` token later in the file
    (strings, comments mid-file) cannot append junk.
    """
    pkgs: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("//", "/*", "*")):
            continue
        m = _SCALA_PACKAGE_LINE_RE.match(stripped)
        if m:
            pkgs.append(m.group(1))
            continue
        break
    return ".".join(pkgs)


_JPMS_PROVIDES_RE = re.compile(
    r"provides\s+([\w.]+)\s+with\s+([\w.,\s]+);",
    re.MULTILINE,
)
_JPMS_EXPORTS_RE = re.compile(
    r"\bexports\s+([\w.]+)",
    re.MULTILINE,
)
_JAVA_COMMENT_OR_STRING_RE = re.compile(
    r'"(?:[^"\\]|\\.)*"|//[^\n]*|/\*.*?\*/',
    re.DOTALL,
)


def _scan_jpms_provides(
    repo_path: Path, *, prune_nested_git: bool = True, snapshot: Any | None = None
) -> dict[str, tuple[str, ...]]:
    """Scan ``module-info.java`` files for ``provides X with Y, Z`` directives.

    Returns a mapping iface_fqn → impl_fqns identical in shape to
    ``_scan_meta_inf_services``, so the two sources merge cleanly. Cheap
    regex scan — the module-info syntax is restrictive enough that a
    real parser is unnecessary, and avoiding the AST round-trip keeps
    the warmup fast.
    """
    out: dict[str, list[str]] = {}
    for mi in glob_via(
        snapshot, repo_path, "module-info.java", prune_nested_git=prune_nested_git
    ):
        if not mi.is_file():
            continue
        try:
            text = mi.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for m in _JPMS_PROVIDES_RE.finditer(text):
            iface = m.group(1).strip()
            impls = [s.strip() for s in m.group(2).split(",") if s.strip()]
            if iface and impls:
                out.setdefault(iface, []).extend(impls)
    return {k: tuple(v) for k, v in out.items()}


def _scan_jpms_exports(
    repo_path: Path, *, prune_nested_git: bool = True, snapshot: Any | None = None
) -> dict[str, frozenset[str]]:
    """Scan ``module-info.java`` files for ``exports <pkg>;`` directives.

    Keyed by module directory (relative to repo_root). For paths containing
    ``/src/``, the module directory is the path before ``/src/``; for root
    or top-level module files, it is the enclosing directory (or ``""`` for root).
    Ignores test ``module-info.java`` files and comments/strings.
    """
    out: dict[str, set[str]] = {}
    for mi in glob_via(
        snapshot, repo_path, "module-info.java", prune_nested_git=prune_nested_git
    ):
        if not mi.is_file():
            continue
        try:
            rel = mi.relative_to(repo_path).as_posix()
        except ValueError:
            continue
        if "/src/test/" in rel or rel.startswith("src/test/") or "/test/" in rel:
            continue
        if "/src/" in rel:
            mod_dir = rel.split("/src/", 1)[0]
        else:
            mod_dir = rel.rsplit("/", 1)[0] if "/" in rel else ""
        try:
            text = mi.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        clean_text = _JAVA_COMMENT_OR_STRING_RE.sub(" ", text)
        pkgs = set()
        for m in _JPMS_EXPORTS_RE.finditer(clean_text):
            pkg = m.group(1).strip()
            if pkg:
                pkgs.add(pkg)
        out.setdefault(mod_dir, set()).update(pkgs)
    return {k: frozenset(v) for k, v in out.items()}


def _scan_meta_inf_services(
    repo_path: Path, *, prune_nested_git: bool = True, snapshot: Any | None = None
) -> dict[str, tuple[str, ...]]:
    """Scan META-INF/services/ directories for SPI declarations."""
    services: dict[str, list[str]] = {}
    for services_dir in glob_via(
        snapshot, repo_path, "META-INF/services", prune_nested_git=prune_nested_git
    ):
        if not services_dir.is_dir():
            continue
        try:
            for entry in services_dir.iterdir():
                if not entry.is_file():
                    continue
                iface_fqn = entry.name
                try:
                    text = entry.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                impls: list[str] = []
                for line in text.splitlines():
                    line = line.strip()
                    if line and not line.startswith("#"):
                        # Remove inline comments
                        line = line.split("#")[0].strip()
                        if line:
                            impls.append(line)
                if impls:
                    services.setdefault(iface_fqn, []).extend(impls)
        except OSError:
            continue
    return {k: tuple(v) for k, v in services.items()}


def _scan_spring_autoconfig(
    repo_path: Path, *, prune_nested_git: bool = True, snapshot: Any | None = None
) -> dict[str, tuple[str, ...]]:
    """Scan spring.factories and Boot 3 AutoConfiguration.imports."""
    result: dict[str, list[str]] = {}

    # spring.factories (Boot 2 style)
    for factories in glob_via(
        snapshot, repo_path, "META-INF/spring.factories", prune_nested_git=prune_nested_git
    ):
        if not factories.is_file():
            continue
        try:
            text = factories.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        current_key = ""
        current_values: list[str] = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line and not line.startswith("\\"):
                if current_key and current_values:
                    rel = str(factories.relative_to(repo_path).as_posix())
                    result.setdefault(rel, []).extend(current_values)
                key, _, val = line.partition("=")
                current_key = key.strip()
                val = val.strip().rstrip("\\").strip()
                current_values = [v.strip() for v in val.split(",") if v.strip()]
            elif line.startswith("\\") or (current_key and line):
                val = line.lstrip("\\").strip()
                current_values.extend(v.strip() for v in val.split(",") if v.strip())
        if current_key and current_values:
            rel = str(factories.relative_to(repo_path).as_posix())
            result.setdefault(rel, []).extend(current_values)

    # Boot 3 style: META-INF/spring/*.imports
    for imports_file in glob_via(
        snapshot, repo_path, "META-INF/spring/*.imports", prune_nested_git=prune_nested_git
    ):
        if not imports_file.is_file():
            continue
        try:
            text = imports_file.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        fqns: list[str] = []
        for line in text.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                fqns.append(line)
        if fqns:
            rel = str(imports_file.relative_to(repo_path).as_posix())
            result.setdefault(rel, []).extend(fqns)

    return {k: tuple(v) for k, v in result.items()}


#: Runtime resource files that name a class for a framework to load: Hibernate
#: ``metadata_builder_contributor`` in ``application.yml``, an H2 ``CREATE
#: ALIAS ... FOR "pkg.Cls.method"`` in an init ``.sql``, a MyBatis
#: ``typeHandler=`` in a mapper ``.xml``, a P6Spy ``logMessageFormat=`` in a
#: ``.properties``, a ``<servlet-class>`` or ``<filter-class>`` in a WAR's
#: ``WEB-INF/web.xml`` (the Maven ``src/main/webapp`` layout and the Ant
#: ``WebContent`` and ``web`` ones). Main resources only: a class named by test
#: resources alone is not live code.
_RESOURCE_CLASS_FILES: tuple[str, ...] = (
    *(
        f"src/main/resources/*{suffix}"
        for suffix in (".xml", ".yml", ".yaml", ".properties", ".sql")
    ),
    "src/main/webapp/WEB-INF/web.xml",
    "WebContent/WEB-INF/web.xml",
    "web/WEB-INF/web.xml",
)
#: A dotted name ending in a capitalised segment: ``com.acme.db.JsonTypeHandler``,
#: also out of ``com.acme.db.JsonTypeHandler.parse``. Only a name that resolves
#: to a class in the repository counts, so a framework FQN matches nothing.
_RESOURCE_FQN_RE = re.compile(r"(?<![\w.$])((?:[a-z_][a-z0-9_]*\.)+[A-Z][A-Za-z0-9_]*)")
#: Comments per resource format: a class named only in one is not loaded.
#: XML ``<!-- -->``; YAML ``#`` at a line start or after whitespace;
#: ``.properties`` comment lines (``#`` or ``!``); SQL ``--`` and ``/* */``.
_YAML_COMMENT_RE = re.compile(r"(?:^|(?<=\s))#[^\n]*")
_RESOURCE_COMMENT_RE: dict[str, re.Pattern[str]] = {
    ".xml": re.compile(r"<!--.*?-->", re.DOTALL),
    ".yml": _YAML_COMMENT_RE,
    ".yaml": _YAML_COMMENT_RE,
    ".properties": re.compile(r"^[ \t]*[#!][^\n]*", re.MULTILINE),
    ".sql": re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL),
}
#: Data dumps (a seed ``.sql`` of many megabytes) are skipped unread.
#: Ceiling: a class named only inside such a file is missed.
_RESOURCE_MAX_BYTES = 1_000_000


def resource_class_names(ctx: ResolverContext) -> set[str]:
    """Fully qualified class names written in a module's main resource files.

    The resource-file counterpart of ``META-INF/services`` and of the Gradle
    names in ``jvm_gradle.build_script_class_names``: a framework reads the
    name and loads the class by reflection, so no source refers to it.
    """
    names: set[str] = set()
    if ctx.repo_path is None:
        return names
    for resource in glob_via(
        getattr(ctx, "walk_snapshot", None),
        ctx.repo_path,
        _RESOURCE_CLASS_FILES,
        prune_nested_git=ctx.prune_nested_git,
    ):
        try:
            if resource.stat().st_size > _RESOURCE_MAX_BYTES:
                continue
            text = resource.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        comments = _RESOURCE_COMMENT_RE.get(resource.suffix.lower())
        if comments is not None:
            text = comments.sub(" ", text)
        names.update(_RESOURCE_FQN_RE.findall(text))
    return names


def build_jvm_workspace_index(ctx: ResolverContext) -> JvmWorkspaceIndex:
    """Build the JVM workspace index from all ``.java`` and ``.kt`` files in the path set.

    One pass over the path set, taking each file's text from the source map
    the pipeline already filled and falling back to disk per file. The three
    resource scans below share the context's single walk rather than each
    walking the tree again — on a large JVM repo those walks, not the file
    scan, were the bulk of this function.
    """
    index = JvmWorkspaceIndex()

    if ctx.repo_path is None:
        return index

    repo_path = ctx.repo_path.resolve()
    # ``getattr``, not attribute access: the call resolver builds these
    # indexes from a minimal stand-in context that carries neither field
    # (``call_language_strategies._Ctx``). A miss means disk and a live walk, which
    # is what that path did before.
    source_map = getattr(ctx, "source_map", None)
    snapshot = getattr(ctx, "walk_snapshot", None)

    # Group files by package
    pkg_files: dict[str, list[str]] = {}
    pkg_types: dict[str, dict[str, list[str]]] = {}

    for path in ctx.sorted_paths:
        if not path.endswith((".java", ".kt", ".scala")):
            continue

        abs_path = str((repo_path / path).resolve())
        # The map lookup is here, not inside the cached scan: an lru_cache
        # cannot take a dict, and the fallback still wants its cache.
        data = source_map.get(path) if source_map is not None else None
        if data is not None:
            package, top_types = _scan_jvm_text(abs_path, decode_source(data))
        else:
            package, top_types = _scan_jvm_file(abs_path)
        if not package:
            continue

        pkg_files.setdefault(package, []).append(path)
        index.file_to_package[path] = package

        type_map = pkg_types.setdefault(package, {})
        for type_name in top_types:
            type_map.setdefault(type_name, []).append(path)
            fqn = f"{package}.{type_name}"
            index.fqn_to_files.setdefault(fqn, []).append(path)

    # Build JvmPackage objects
    for pkg_fqn, files in pkg_files.items():
        files.sort()
        exported = {
            name: tuple(file_list)
            for name, file_list in pkg_types.get(pkg_fqn, {}).items()
        }
        index.packages[pkg_fqn] = JvmPackage(
            fqn=pkg_fqn,
            files=tuple(files),
            exported_top_level=exported,
        )

    # Scan META-INF resources + JPMS module-info.java provides directives
    # (cheap glob, O(matching files)). Both populate ``services``; later
    # phases treat any FQN listed there as reachable.
    try:
        services = _scan_meta_inf_services(
            repo_path, prune_nested_git=ctx.prune_nested_git, snapshot=snapshot
        )
        jpms = _scan_jpms_provides(
            repo_path, prune_nested_git=ctx.prune_nested_git, snapshot=snapshot
        )
        merged: dict[str, list[str]] = {k: list(v) for k, v in services.items()}
        for iface, impls in jpms.items():
            merged.setdefault(iface, []).extend(impls)
        index.services = {k: tuple(v) for k, v in merged.items()}
    except Exception:
        pass
    with contextlib.suppress(Exception):
        index.autoconfig_imports = _scan_spring_autoconfig(
            repo_path, prune_nested_git=ctx.prune_nested_git, snapshot=snapshot
        )
    with contextlib.suppress(Exception):
        index.jpms_exports = _scan_jpms_exports(
            repo_path, prune_nested_git=ctx.prune_nested_git, snapshot=snapshot
        )

    _scan_jvm_file.cache_clear()

    log.debug(
        "Built JVM workspace index",
        packages=len(index.packages),
        fqns=len(index.fqn_to_files),
        files=len(index.file_to_package),
        services=len(index.services),
        autoconfig=len(index.autoconfig_imports),
    )
    return index


_INDEX_KEY = "_jvm_workspace_index"


def get_or_build_jvm_index(ctx: ResolverContext) -> JvmWorkspaceIndex:
    """Return the cached JvmWorkspaceIndex, building it on first access."""
    cached = getattr(ctx, _INDEX_KEY, None)
    if cached is not None:
        return cached
    index = build_jvm_workspace_index(ctx)
    setattr(ctx, _INDEX_KEY, index)
    return index
