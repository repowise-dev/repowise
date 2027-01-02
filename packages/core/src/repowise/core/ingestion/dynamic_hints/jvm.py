"""JVM-wide dynamic-hint extractor (reflection, mocking, MapStruct, Boot).

The Spring-specific extractor handles ``getBean`` / ``@Bean`` factories.
This module covers the JVM patterns that aren't Spring-bound:

- **Reflection** — ``Class.forName("a.b.C")`` and
  ``Mockito.mock(X.class)`` / ``Mockito.spy(X.class)`` /
  ``mockk<X>()`` (Kotlin).
- **MapStruct factories** — ``Mappers.getMapper(XMapper.class)`` resolves
  the runtime impl ``XMapperImpl`` (synthesised in Phase 2) plus the
  ``XMapper`` interface file.
- **Boot entry point** — ``SpringApplication.run(X.class, args)`` and the
  Kotlin ``runApplication<X>(args)`` form mark X as a Boot entry.
- **Jackson polymorphic deserialisation** — ``objectMapper.readValue(json,
  X.class)`` / ``new Gson().fromJson(json, X.class)`` produce weak edges
  to X's defining file so a class that is only ever deserialised from JSON
  is not flagged as dead.
- **Classpath resources** — ``X.class.getResourceAsStream("view.js")``,
  ``new ClassPathResource("db/init.sql")``, a Wicket
  ``new JavaScriptResourceReference(X.class, "x.js")`` and a ``"classpath:..."`` string
  read a file the build copied from a resource or source root.
- **JavaBeans ``BeanInfo``** — ``java.beans.Introspector`` loads ``XBeanInfo``
  by name for a bean ``X`` of the same package, so ``X`` reaches it.

The detection gate is *any* ``.java`` or ``.kt`` file in the repo (the
patterns are JVM-wide, not Spring-only), keeping the scan free for
non-JVM repos.
"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path

from ...entry_candidacy import KOTLIN_RUN_APPLICATION_RE, SPRING_BOOT_RUN_RE
from ..type_names import bare_type_name
from .base import DynamicEdge, DynamicHintExtractor

# Ecosystem dirs on top of the shared prune set in _walk.PRUNED_DIRS.
_SKIP_DIRS = {"build", "target", "out"}

_TYPE_DECL_RE = re.compile(r"\b(?:class|interface|record|enum)\s+([A-Z]\w*)")
_KOTLIN_TYPE_DECL_RE = re.compile(r"\b(?:class|interface|object)\s+([A-Z]\w*)")

# Class.forName("a.b.C") / Class.forName("a.b.C", true, classLoader)
_CLASS_FORNAME_RE = re.compile(r"Class\.forName\s*\(\s*[\"']([\w.$]+)[\"']")

# Mockito.mock(X.class) / Mockito.spy(X.class) / Mockito.mock(X.class, ...)
_MOCKITO_RE = re.compile(r"Mockito\.(?:mock|spy)\s*\(\s*([A-Z]\w*)\s*\.class")
# Kotlin: mockk<X>() / spyk<X>() / spyk(X::class)
_MOCKK_RE = re.compile(r"\b(?:mockk|spyk)\s*<\s*([A-Z]\w*)\s*>")

# MapStruct: Mappers.getMapper(XMapper.class)
_MAPSTRUCT_RE = re.compile(r"Mappers\.getMapper\s*\(\s*([A-Z]\w*)\s*\.class")

# Spring Boot entry: SpringApplication.run(MyApp.class, args) and Kotlin's
# runApplication<MyApp>(*args), shared with ingestion's entry-point rule.
_BOOT_RUN_RE = SPRING_BOOT_RUN_RE
_KOTLIN_RUN_APP_RE = KOTLIN_RUN_APPLICATION_RE

# Jackson / Gson: objectMapper.readValue(json, X.class) / gson.fromJson(json, X.class)
_JSON_READ_RE = re.compile(
    r"\.(?:readValue|fromJson|convertValue|treeToValue)\s*\([^)]*?([A-Z]\w*)\s*\.class"
)

# Constructor.newInstance / Method.invoke type references — best-effort.
_REFLECTION_INVOKE_RE = re.compile(
    r"\.getDeclared(?:Method|Field|Constructor)\s*\(\s*[\"'](\w+)[\"']"
)


# A literal classpath resource. The name starts at the classpath root, or, with
# no leading slash, at the package of the class it is read through.
_RESOURCE_RE = re.compile(
    # Read through a class: a relative name starts at that class's package.
    r"\b(?:getResource(?:AsStream)?|\w*ResourceReference)\s*\("
    r"\s*(?:[\w.]+\.class\s*,\s*)?\"([^\"\n]+)\""
    # Read through a class loader: the name starts at the classpath root.
    r"|\b(?:ClassPathResource|getResources)\s*\(\s*\"([^\"\n]+)\""
    r"|\"classpath\*?:([^\"\n*]+)\""
)
#: What a build copies onto the classpath as it is: ``src/main/resources/`` and
#: the files kept beside the classes.
_CLASSPATH_ROOT_RE = re.compile(r"^(?:.*/)?src/\w+/(?:resources|java|kotlin)/")
_BEAN_INFO = "BeanInfo"


class JvmDynamicHints(DynamicHintExtractor):
    """Discover JVM reflection / Mockito / MapStruct / Boot / Jackson patterns."""

    name = "jvm"

    def extract(self, repo_root: Path) -> list[DynamicEdge]:
        edges: list[DynamicEdge] = []

        # Build maps: short type name → file, AND fully-qualified type name → file.
        type_to_file: dict[str, str] = {}
        fqn_to_file: dict[str, str] = {}
        sources: list[tuple[Path, str, str]] = []  # (path, text, lang)
        repo_root_resolved = repo_root.resolve()

        for ext, lang in ((".java", "java"), (".kt", "kotlin")):
            for src in self._rglob(repo_root, f"*{ext}"):
                try:
                    rel_path = src.resolve().relative_to(repo_root_resolved)
                except ValueError:
                    continue
                if any(part in _SKIP_DIRS for part in rel_path.parts):
                    continue
                try:
                    text = src.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                rel = rel_path.as_posix()
                sources.append((src, text, lang))

                # Extract package declaration to build FQNs.
                pkg_match = re.search(r"^[^\S\n]*package\s+([\w.]+)", text, re.MULTILINE)
                pkg = pkg_match.group(1) if pkg_match else ""

                pattern = _KOTLIN_TYPE_DECL_RE if lang == "kotlin" else _TYPE_DECL_RE
                for match in pattern.finditer(text):
                    name = match.group(1)
                    type_to_file.setdefault(name, rel)
                    if pkg:
                        fqn_to_file.setdefault(f"{pkg}.{name}", rel)

        def _emit(src_rel: str, target_rel: str | None, suffix: str) -> None:
            if target_rel and target_rel != src_rel:
                edges.append(
                    DynamicEdge(
                        source=src_rel,
                        target=target_rel,
                        edge_type="dynamic_uses",
                        hint_source=f"{self.name}:{suffix}",
                    )
                )

        for src, text, _lang in sources:
            try:
                rel = src.resolve().relative_to(repo_root_resolved).as_posix()
            except ValueError:
                continue

            for match in _CLASS_FORNAME_RE.finditer(text):
                fqn = match.group(1)
                target = fqn_to_file.get(fqn) or type_to_file.get(bare_type_name(fqn))
                _emit(rel, target, "class_forname")

            for match in _MOCKITO_RE.finditer(text):
                _emit(rel, type_to_file.get(match.group(1)), "mockito")

            for match in _MOCKK_RE.finditer(text):
                _emit(rel, type_to_file.get(match.group(1)), "mockk")

            for match in _MAPSTRUCT_RE.finditer(text):
                _emit(rel, type_to_file.get(match.group(1)), "mapstruct")

            for match in _BOOT_RUN_RE.finditer(text):
                _emit(rel, type_to_file.get(match.group(1)), "spring_boot_run")

            for match in _KOTLIN_RUN_APP_RE.finditer(text):
                _emit(rel, type_to_file.get(match.group(1)), "spring_boot_run")

            for match in _JSON_READ_RE.finditer(text):
                _emit(rel, type_to_file.get(match.group(1)), "jackson_readvalue")

        edges.extend(self._resource_edges(repo_root, sources))
        for fqn, info in fqn_to_file.items():
            if fqn.endswith(_BEAN_INFO) and len(fqn) > len(_BEAN_INFO):
                bean = fqn_to_file.get(fqn[: -len(_BEAN_INFO)])
                if bean:
                    _emit(bean, info, "beaninfo")

        return edges

    def _on_classpath(self, repo_root: Path, root: Path, names: set[str]) -> dict[str, list[str]]:
        """Classpath path -> repo files there, for the files called one of *names*."""
        found: dict[str, list[str]] = {}
        for path in self._rglob(repo_root, "*"):
            if path.name not in names or not path.is_file():
                continue
            rel = path.resolve().relative_to(root).as_posix()
            if at_root := _CLASSPATH_ROOT_RE.match(rel):
                found.setdefault(rel[at_root.end() :], []).append(rel)
        return found

    def _resource_edges(
        self, repo_root: Path, sources: list[tuple[Path, str, str]]
    ) -> list[DynamicEdge]:
        """An edge from each source to the classpath file it loads by a literal name."""
        root = repo_root.resolve()
        read = _resources_read(root, sources)
        if not read:
            return []
        on_classpath = self._on_classpath(repo_root, root, {n.rpartition("/")[2] for _, n in read})
        edges = []
        for rel, name in read:
            for target in _resource_files(rel, name, on_classpath):
                if target != rel:
                    edges.append(
                        DynamicEdge(
                            source=rel,
                            target=target,
                            edge_type="dynamic_uses",
                            hint_source=f"{self.name}:classpath_resource",
                        )
                    )
        return edges


def _module_of(path: str) -> str:
    """The module folder above *path*'s ``src/``, ``""`` for the root module."""
    return path.partition("/src/")[0] if "/src/" in path else ""


def _resources_read(root: Path, sources: list[tuple[Path, str, str]]) -> list[tuple[str, str]]:
    """``(source, resource as written)`` for each literal classpath read."""
    read: list[tuple[str, str]] = []
    for src, text, _lang in sources:
        if "esource" in text or "classpath" in text:
            rel = src.resolve().relative_to(root).as_posix()
            read += [
                (rel, m.group(1) or "/" + (m.group(2) or m.group(3)).lstrip("/"))
                for m in _RESOURCE_RE.finditer(text)
            ]
    return read


def _resource_files(source: str, name: str, on_classpath: dict[str, list[str]]) -> list[str]:
    """The files *name*, read in *source*, can mean: its own module's when it has one."""
    at_root = _CLASSPATH_ROOT_RE.match(source)
    package = source[at_root.end() :].rpartition("/")[0] if at_root else ""
    tries = [name.lstrip("/")]
    if package and not name.startswith("/"):
        tries.insert(0, posixpath.normpath(f"{package}/{name}"))
    files = next((on_classpath[t] for t in tries if t in on_classpath), [])
    module = _module_of(source)
    own = [f for f in files if _module_of(f) == module]
    return own or files
