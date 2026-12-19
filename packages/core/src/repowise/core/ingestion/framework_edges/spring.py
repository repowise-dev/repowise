"""Spring + Spring Boot framework edges (DI, routing, Spring Data, autoconfig).

Expanded in Phase 4 of the JVM parity plan. The handler now covers:

- **Stereotype detection** — ``@Component`` / ``@Service`` / ``@Repository``
  / ``@Controller`` / ``@RestController`` / ``@Configuration`` /
  ``@ControllerAdvice`` / ``@RestControllerAdvice``.
- **Field injection** — ``@Autowired`` / ``@Inject`` / ``@Resource`` on
  fields, mapped to the field type's defining file.
- **Constructor injection** — explicit constructors annotated
  ``@Autowired`` or the single implicit constructor (Spring 4.3+);
  **plus** Lombok ``@RequiredArgsConstructor`` / ``@AllArgsConstructor``
  on a stereotype class, which synthesize a constructor over the
  ``final`` (RAC) or all (AAC) declared fields.
- **``@Bean`` factories** — Java and Kotlin signatures.
- **Bean methods**: a ``framework_binds`` edge, ``hint_source="spring_bean"``, from the
  constructor (from the class, for a field) to the ``@Bean`` method Spring injects at a
  qualified injection point, as :mod:`repowise.core.ingestion.spring_beans` chooses it. A
  repository with an ``ImportBeanDefinitionRegistrar``, an ``ImportSelector``, a
  ``BeanDefinitionRegistryPostProcessor``, or a Kotlin file that names a stereotype, ``@Bean``
  or a qualifier, also in a comment or a string, gets none of these edges, and a
  constructor or a bean method that starts on the line of another of its name gets none.
  A file whose Spring annotations are all written with a space or a comment after ``@``,
  which Java allows, is not read, nor is an annotation of the repository declared so: a
  bean declared there is hidden, and the bean method given may be wrong.
- **Spring Data repositories** — any interface extending
  ``CrudRepository`` / ``JpaRepository`` / ``MongoRepository`` /
  friends becomes an entry point (the impl is generated at runtime).
- **Route handlers**: every ``@GetMapping`` / ``@RequestMapping`` method is
  bound from its file's module symbol, the shape Express routes take, read
  through the recogniser the HTTP contract dialect shares.
- **Autoconfig consumer edges** — emit edges from each
  ``META-INF/spring/...AutoConfiguration.imports`` file (and
  ``spring.factories``) to the listed FQNs so the resource file
  shows as the importer (the FQN files were already stamped
  ``is_reachability_root`` during the JVM warmup).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...analysis.dead_code.decorator_rules import _decorator_bases
from ...analysis.dead_code.meta_annotations import MetaAnnotations
from ...symbol_spans import symbol_at
from .. import spring_beans
from ..framework_routes import spring_routes
from ..resolvers import ResolverContext
from ..symbol_identity import module_symbol_id
from ..type_names import bare_type_name, strip_type_arguments
from .base import (
    DetectionContext,
    FrameworkHandler,
    _add_edge_if_new,
    _build_class_to_file,
    add_symbol_edge,
    build_type_to_symbol,
    read_text,
    source_text,
)
from .scan_cache import scans_of

if TYPE_CHECKING:
    import networkx as nx


_SPRING_BEAN_ANNOT = tuple(f"@{name}" for name in spring_beans.COMPONENTS)
_SPRING_INJECT_FIELD_RE = re.compile(
    r"@(?:Autowired|Inject|Resource)\s+(?:private|protected|public|final|\s)*\s*([A-Z][\w<>,\s.]*?)\s+\w+\s*[;=]"
)
_SPRING_CTOR_PARAM_RE = re.compile(r"\b([A-Z]\w*)\s+\w+\s*[,)]")
_SPRING_BEAN_METHOD_RE = re.compile(
    r"@Bean\b[^\n]*\n\s*(?:public|protected|private|static|final|\s)+\s*([A-Z]\w*)\s+\w+\s*\("
)
_SPRING_BEAN_METHOD_KOTLIN_RE = re.compile(
    r"@Bean\b[^\n]*\n\s*(?:public|protected|private|internal|fun|open|\s)+\s*\w+\s*\([^)]*\)\s*:\s*([A-Z]\w*)"
)

# Lombok constructor-synthesis annotations. RAC = constructor over every
# ``final`` (and ``@NonNull``) field; AAC = constructor over every field.
_LOMBOK_RAC_ANNOT = ("@RequiredArgsConstructor", "@AllArgsConstructor", "@Data")
# Lombok's `@Value` makes a class immutable and takes no argument; Spring's
# takes a property expression and sits on a field. Matching the bare spelling
# is what separates them — reading `@Value("${app.name}")` as Lombok turns
# every field in the class into a constructor parameter.
_LOMBOK_VALUE_RE = re.compile(r"@Value\s*(?![(\w])")

# Spring Data repository base interfaces — any interface extending one of
# these has Spring-generated impls at runtime and must be treated as an
# entry point. List covers spring-data-commons + jpa / mongodb / r2dbc /
# elasticsearch / neo4j / couchbase / cassandra / redis flavours.
_SPRING_DATA_BASES: frozenset[str] = frozenset({
    "Repository",
    "CrudRepository",
    "PagingAndSortingRepository",
    "JpaRepository",
    "ReactiveCrudRepository",
    "ReactiveSortingRepository",
    "RxJava3CrudRepository",
    "MongoRepository",
    "ReactiveMongoRepository",
    "R2dbcRepository",
    "ElasticsearchRepository",
    "ReactiveElasticsearchRepository",
    "Neo4jRepository",
    "ReactiveNeo4jRepository",
    "CouchbaseRepository",
    "ReactiveCouchbaseRepository",
    "CassandraRepository",
    "ReactiveCassandraRepository",
    "KeyValueRepository",
    "QueryByExampleExecutor",
    "JpaSpecificationExecutor",
})

# Spring base classes the servlet container instantiates without any source
# naming the subclass: Spring Boot's WAR bootstrap, and the classic Spring MVC
# ``WebApplicationInitializer`` implementations it finds on the classpath.
_SERVLET_INITIALIZER_BASES: frozenset[str] = frozenset({
    "SpringBootServletInitializer",
    "AbstractAnnotationConfigDispatcherServletInitializer",
    "AbstractDispatcherServletInitializer",
})

# Java field declaration with optional ``final`` modifier — used for
# Lombok RAC ctor-param inference. Captures the type's head identifier.
_JAVA_FINAL_FIELD_RE = re.compile(
    r"^\s*(?:private|protected|public|\s)*\s*(?:(final)\s+|@NonNull\s+)?"
    r"([A-Z]\w*)\s*(?:<[^>]+>)?\s+(\w+)\s*[;=]",
    re.MULTILINE,
)


def _has_spring_imports(parsed_files: dict[str, Any]) -> bool:
    for parsed in parsed_files.values():
        if parsed.file_info.language not in ("java", "kotlin"):
            continue
        for imp in parsed.imports:
            if imp.module_path.startswith("org.springframework"):
                return True
    return False


def _extends_any(parsed: Any, bases: frozenset[str]) -> bool:
    """True if a Java/Kotlin type in *parsed* extends or implements one of *bases*.

    The parent is matched by its simple name, without generic arguments or a
    package.
    """
    if parsed.file_info.language not in ("java", "kotlin"):
        return False
    for rel in parsed.heritage:
        if rel.kind in ("extends", "implements"):
            base = rel.parent_name.split("<")[0].rsplit(".", 1)[-1].strip()
            if base in bases:
                return True
    return False


def _is_spring_data_repo(parsed: Any) -> bool:
    """True if *parsed* is a Java/Kotlin interface extending a Spring Data base."""
    return _extends_any(parsed, _SPRING_DATA_BASES)


def _is_servlet_initializer(parsed: Any) -> bool:
    """True if *parsed* declares a class the servlet container bootstraps."""
    return _extends_any(parsed, _SERVLET_INITIALIZER_BASES)


def _owner_at_offset(parsed: Any, text: str, offset: int) -> str | None:
    """The innermost declared type whose body contains *offset*.

    The injection regexes scan whole-file text with no scope awareness, so the
    owner has to come from the match position. Taking the type the file is
    named for instead attributes a nested ``@Configuration``'s injections to the
    outer class -- and finds nothing at all in a file whose stem names no type.
    """
    line = text.count("\n", 0, offset) + 1
    types = (s for s in parsed.symbols if s.kind in ("class", "interface", "record", "enum"))
    best = symbol_at(types, line)
    return best.id if best is not None else None


def _scan_lombok_ctor_params(text: str) -> list[tuple[str, int]]:
    """Return Lombok-synthesized constructor param types (head identifiers).

    For a class annotated ``@RequiredArgsConstructor`` (or ``@Data``), this
    is every ``final`` field's head type; for ``@AllArgsConstructor`` (or
    ``@Value``), every field's head type. Builtin types are filtered.
    """
    is_rac = any(a in text for a in _LOMBOK_RAC_ANNOT)
    is_aac = "@AllArgsConstructor" in text or bool(_LOMBOK_VALUE_RE.search(text))
    if not (is_rac or is_aac):
        return []

    params: list[tuple[str, int]] = []
    for m in _JAVA_FINAL_FIELD_RE.finditer(text):
        is_final = bool(m.group(1))
        type_head = m.group(2)
        if type_head in ("String", "Integer", "Long", "Boolean", "Double",
                         "Float", "Byte", "Short", "Character", "Object",
                         "List", "Map", "Set", "Collection"):
            continue
        if is_aac or (is_rac and is_final):
            params.append((type_head, m.start()))
    return params


def _add_route_handler_edges(
    graph: nx.DiGraph, parsed_files: dict[str, Any], ctx: ResolverContext
) -> int:
    """Bind each mapped method from its file's module symbol.

    The route is declared on the handler itself, so no call site names it;
    the edge is what says the framework dispatches to it. Not gated on a
    stereotype: an OpenAPI-generated ``*Api`` interface carries the mappings
    its ``@RestController`` implementation serves.
    """
    count = 0
    for path, parsed in parsed_files.items():
        if parsed.file_info.language not in ("java", "kotlin"):
            continue
        text = source_text(path, parsed, ctx.source_map or {})
        methods = [s for s in parsed.symbols if s.kind in ("method", "function")]
        for route in spring_routes(text):
            line = text.count("\n", 0, route.offset) + 1
            # A JVM method's span starts at its annotations, so the innermost
            # method holding the annotation's line is the one it sits on.
            handler = symbol_at(methods, line)
            if handler is not None:
                count += add_symbol_edge(graph, module_symbol_id(path), handler.id)
    return count


def _bind_injected_symbol(
    graph: nx.DiGraph, type_to_symbol: dict[str, str], owner: str | None, type_name: str
) -> int:
    if owner is None:
        return 0
    target = type_to_symbol.get(strip_type_arguments(type_name).strip())
    if target is None:
        return 0
    return 1 if add_symbol_edge(graph, owner, target) else 0


def _mark_spring_data_repos(graph: nx.DiGraph, parsed_files: dict[str, Any]) -> None:
    # ---- 1. Spring Data repository entries ----
    # Mark the interface file node ``is_entry_point=True`` so the dead-code
    # analyzer doesn't flag it. The generated impl never appears in source,
    # so the interface itself is the only thing we can anchor against.
    for path, parsed in parsed_files.items():
        if _is_spring_data_repo(parsed):
            node = graph.nodes.get(path)
            if node is not None:
                node["is_entry_point"] = True
                node["framework_role"] = "spring_data_repository"


def _mark_servlet_initializers(graph: nx.DiGraph, parsed_files: dict[str, Any]) -> None:
    # ---- 1b. Servlet initializers ----
    # ``SpringBootServletInitializer`` (WAR deployment) and the Spring MVC
    # dispatcher initializers are instantiated by the servlet container, so
    # no source names them.
    for path, parsed in parsed_files.items():
        if _is_servlet_initializer(parsed):
            node = graph.nodes.get(path)
            if node is not None:
                node["is_entry_point"] = True
                node["framework_role"] = "spring_servlet_initializer"


def _stamp_bean_role(graph: nx.DiGraph, path: str) -> None:
    # Stamp the framework role + entry-point flag. Spring instantiates
    # every stereotype-annotated class at startup via classpath scanning,
    # so no source caller exists; the file must read as live regardless
    # of in_degree.
    node = graph.nodes.get(path)
    if node is not None:
        node["framework_role"] = node.get("framework_role") or "spring_stereotype"
        node["is_entry_point"] = True


def _link_type_targets(
    graph: nx.DiGraph,
    source_path: str,
    type_name: str,
    path_set: set[str],
    resolve_type: Callable[[str], list[str]],
) -> int:
    added = 0
    for target in resolve_type(type_name):
        if target in path_set and _add_edge_if_new(graph, source_path, target):
            added += 1
    return added


def _inject_field_edges(
    graph: nx.DiGraph,
    parsed: Any,
    text: str,
    path: str,
    path_set: set[str],
    resolve_type: Callable[[str], list[str]],
    type_to_symbol: dict[str, str],
) -> int:
    # 2a. Field injection (@Autowired / @Inject / @Resource)
    count = 0
    for m in _SPRING_INJECT_FIELD_RE.finditer(text):
        type_name = m.group(1).split("<")[0].strip()
        count += _bind_injected_symbol(
            graph, type_to_symbol, _owner_at_offset(parsed, text, m.start()), type_name
        )
        count += _link_type_targets(graph, path, type_name, path_set, resolve_type)
    return count


def _inject_explicit_ctor_edges(
    graph: nx.DiGraph,
    parsed: Any,
    text: str,
    path: str,
    path_set: set[str],
    resolve_type: Callable[[str], list[str]],
    type_to_symbol: dict[str, str],
) -> int:
    # 2b. Constructor parameter injection — explicit ctors
    count = 0
    ctor_pattern = (
        r"(?:@Autowired\s*\n\s*)?(?:public|protected|private|\s)*"
        + re.escape(Path(path).stem)
        + r"\s*\(([^)]*)\)"
    )
    for ctor_match in re.finditer(ctor_pattern, text):
        params = ctor_match.group(1)
        if not params.strip():
            continue
        owner = _owner_at_offset(parsed, text, ctor_match.start())
        for pm in _SPRING_CTOR_PARAM_RE.finditer(params + ","):
            type_name = pm.group(1)
            if type_name in ("String", "Integer", "Long", "Boolean", "Double", "Float"):
                continue
            count += _bind_injected_symbol(graph, type_to_symbol, owner, type_name)
            count += _link_type_targets(graph, path, type_name, path_set, resolve_type)
    return count


def _inject_lombok_ctor_edges(
    graph: nx.DiGraph,
    parsed: Any,
    text: str,
    path: str,
    path_set: set[str],
    resolve_type: Callable[[str], list[str]],
    type_to_symbol: dict[str, str],
) -> int:
    # 2c. Lombok @RequiredArgsConstructor / @AllArgsConstructor / @Data
    count = 0
    for type_name, offset in _scan_lombok_ctor_params(text):
        count += _bind_injected_symbol(
            graph, type_to_symbol, _owner_at_offset(parsed, text, offset), type_name
        )
        count += _link_type_targets(graph, path, type_name, path_set, resolve_type)
    return count


def _inject_bean_factory_edges(
    graph: nx.DiGraph,
    text: str,
    path: str,
    path_set: set[str],
    resolve_type: Callable[[str], list[str]],
) -> int:
    # 2d. @Bean factory methods → return-type file
    if "@Configuration" not in text:
        return 0
    count = 0
    for pattern in (_SPRING_BEAN_METHOD_RE, _SPRING_BEAN_METHOD_KOTLIN_RE):
        for m in pattern.finditer(text):
            count += _link_type_targets(graph, path, m.group(1), path_set, resolve_type)
    return count


def _process_bean_file(
    graph: nx.DiGraph,
    parsed: Any,
    path: str,
    path_set: set[str],
    resolve_type: Callable[[str], list[str]],
    type_to_symbol: dict[str, str],
) -> int:
    if parsed.file_info.language not in ("java", "kotlin"):
        return 0
    text = read_text(parsed)
    if not text or not any(annot in text for annot in _SPRING_BEAN_ANNOT):
        return 0

    _stamp_bean_role(graph, path)

    count = _inject_field_edges(graph, parsed, text, path, path_set, resolve_type, type_to_symbol)
    count += _inject_explicit_ctor_edges(
        graph, parsed, text, path, path_set, resolve_type, type_to_symbol
    )
    count += _inject_lombok_ctor_edges(
        graph, parsed, text, path, path_set, resolve_type, type_to_symbol
    )
    count += _inject_bean_factory_edges(graph, text, path, path_set, resolve_type)
    return count


def _add_spring_di_edges(
    graph: nx.DiGraph,
    parsed_files: dict[str, Any],
    path_set: set[str],
    resolve_type: Callable[[str], list[str]],
    type_to_symbol: dict[str, str],
) -> int:
    count = 0
    # ---- 2. Per-class DI + @Bean factory edges ----
    for path, parsed in parsed_files.items():
        count += _process_bean_file(
            graph, parsed, path, path_set, resolve_type, type_to_symbol
        )
    return count


def _add_resource_edges(
    graph: nx.DiGraph,
    source: str,
    fqns: Iterable[str],
    path_set: set[str],
    jvm_index: Any,
) -> int:
    if source not in graph:
        graph.add_node(
            source,
            node_type="file",
            language="properties",
            path=source,
            is_reachability_root=True,
        )
    count = 0
    for fqn in fqns:
        # A nested class (``Outer$Factory``) lives in its outer class's file.
        for target in jvm_index.files_for_fqn(fqn.partition("$")[0]):
            if target in path_set and _add_edge_if_new(graph, source, target):
                count += 1
    return count


def _add_spring_autoconfig_edges(
    graph: nx.DiGraph,
    path_set: set[str],
    ctx: ResolverContext,
) -> int:
    # ---- 3. Autoconfig consumer edges ----
    try:
        from ..resolvers.jvm_workspace import get_or_build_jvm_index

        jvm_index = get_or_build_jvm_index(ctx)
    except Exception:
        return 0

    if jvm_index is None:
        return 0

    count = 0
    for resource_path, fqns in jvm_index.autoconfig_imports.items():
        count += _add_resource_edges(graph, resource_path, fqns, path_set, jvm_index)
    # META-INF/services impls — same pattern
    for iface_fqn, impls in jvm_index.services.items():
        source = f"META-INF/services/{iface_fqn}"
        count += _add_resource_edges(graph, source, impls, path_set, jvm_index)
    return count


def _add_spring_edges(
    graph: nx.DiGraph,
    parsed_files: dict[str, Any],
    path_set: set[str],
    ctx: ResolverContext,
) -> int:
    class_to_file = _build_class_to_file(parsed_files, ("java", "kotlin"))
    type_to_symbol = build_type_to_symbol(parsed_files, ("java", "kotlin"))

    # Build interface → list of impl files map from heritage
    impl_map: dict[str, list[str]] = {}
    for path, parsed in parsed_files.items():
        if parsed.file_info.language not in ("java", "kotlin"):
            continue
        for rel in parsed.heritage:
            if rel.kind in ("implements", "extends"):
                impl_map.setdefault(rel.parent_name, []).append(path)

    def _resolve_type(type_name: str) -> list[str]:
        # Strip generics if accidentally passed in
        type_name = type_name.split("<")[0].strip()
        results: list[str] = []
        own = class_to_file.get(type_name)
        if own:
            results.append(own)
        for impl in impl_map.get(type_name, []):
            if impl not in results:
                results.append(impl)
        return results

    _mark_spring_data_repos(graph, parsed_files)
    _mark_servlet_initializers(graph, parsed_files)
    count = _add_spring_di_edges(graph, parsed_files, path_set, _resolve_type, type_to_symbol)
    count += _add_spring_autoconfig_edges(graph, path_set, ctx)
    return count


# Beans the repository registers outside its Java declarations, with names that are not read.
_REGISTRARS = frozenset(
    {
        "ImportBeanDefinitionRegistrar",
        "ImportSelector",
        "DeferredImportSelector",
        "BeanDefinitionRegistryPostProcessor",
    }
)


def _repository_annotations(texts: dict[str, str]) -> dict[str, tuple[frozenset[str], ...]]:
    # Per file, the bare names of the repository's own annotations that carry a stereotype of @Component,
    # and of those that carry @Qualifier, as the file can mean them: a qualified name where it writes it.
    source = {p: t.encode("utf-8", "replace") for p, t in texts.items()}

    def carrying(wanted: frozenset[str]) -> dict[str, frozenset[str]]:
        def carries(blobs: list[str], seen: frozenset[str]) -> bool:
            # Spring's scan reads no annotation that is not retained at run time.
            known = (bare_type_name(b) in wanted or b in seen for b in _decorator_bases(blobs))
            return "RUNTIME" in " ".join(blobs) and any(known)

        meta = MetaAnnotations(source, carries)
        return {
            p: frozenset(
                bare_type_name(n) for n in meta.visible_in(p) if "." not in n or f"@{n}" in text
            )
            for p, text in texts.items()
        }

    stereotypes = carrying(spring_beans.WITH_COMPONENT)
    qualifiers = carrying(spring_beans.QUALIFIERS)
    return {p: (stereotypes[p], qualifiers[p]) for p in texts}


def _one_at(symbols: list[Any], line: int) -> Any:
    # A symbol holds lines and no column, so of two that start on one line neither is chosen.
    found = symbol_at(symbols, line)
    starts = [s.start_line for s in symbols]
    return found if found is not None and starts.count(found.start_line) == 1 else None


def _bind(
    graph: nx.DiGraph,
    parsed_files: dict[str, Any],
    path: str,
    point: spring_beans.Point,
    bean_path: str,
    bean: spring_beans.Declaration,
) -> int:
    own = [s for s in parsed_files[path].symbols if s.name == point.cls]
    source = _one_at([s for s in own if s.kind in ("class", "record", "enum")], point.line)
    # A constructor's parameter binds from the constructor, so a call of it reaches the bean method.
    if point.constructor is not None and source is not None:
        source = _one_at([s for s in own if s.kind == "method"], point.constructor)
    methods = [
        s for s in parsed_files[bean_path].symbols if s.kind == "method" and s.name == bean.method
    ]
    target = _one_at(methods, bean.line)
    if source is None or target is None:
        return 0
    return add_symbol_edge(graph, source.id, target.id, hint_source="spring_bean")


def _spring_files(
    parsed_files: dict[str, Any], ctx: ResolverContext
) -> tuple[dict[str, Any], dict[str, tuple[frozenset[str], ...]]] | None:
    texts = {
        path: source_text(path, parsed, ctx.source_map or {})
        for path, parsed in parsed_files.items()
        if parsed.file_info.language in ("java", "kotlin")
    }
    annotations = _repository_annotations(texts)
    own = frozenset().union(*(s | q for s, q in annotations.values()))
    names = "|".join(map(re.escape, spring_beans.ANNOTATIONS | own))
    gate = re.compile(rf"@(?:[\w.]+\.)?(?:{names})\b")
    scans = scans_of(ctx)
    files = {}
    for path, text in texts.items():
        if gate.search(text):
            if parsed_files[path].file_info.language == "kotlin":
                return None
            files[path] = scans.lookup(
                "spring_beans", parsed_files[path], lambda t=text: spring_beans.read(t)
            )
    return files, annotations


def _carriers(
    files: dict[str, Any],
    parsed_files: dict[str, Any],
    annotations: dict[str, tuple[frozenset[str], ...]],
) -> tuple[dict[str, list], set[bool]]:
    # A bean of a test file is in no context of main code. A label that is not known hides any bean.
    carriers: dict[str, list[tuple[str, spring_beans.Declaration, bool]]] = {}
    unknown: set[bool] = set()
    for path, (declarations, _) in files.items():
        test = parsed_files[path].file_info.is_test
        for declaration in declarations:
            labels = spring_beans.labels(declaration, *annotations[path])
            if labels is None:
                unknown.add(test)
            for label in labels or ():
                carriers.setdefault(label, []).append((path, declaration, test))
    return carriers, unknown


def _add_bean_method_edges(
    graph: nx.DiGraph, parsed_files: dict[str, Any], ctx: ResolverContext
) -> int:
    if any(_extends_any(p, _REGISTRARS) for p in parsed_files.values()):
        return 0
    found = _spring_files(parsed_files, ctx)
    if found is None:
        return 0
    files, annotations = found
    carriers, unknown = _carriers(files, parsed_files, annotations)
    count = 0
    for path, (_, points) in files.items():
        test = parsed_files[path].file_info.is_test
        if any(t <= test for t in unknown):
            continue
        for point in points:
            candidates = [
                (p, d, annotations[p][0])
                for p, d, t in carriers.get(point.qualifier or "", ())
                if test or not t
            ]
            chosen = spring_beans.injected(point, annotations[path][0], candidates)
            if chosen is not None:
                count += _bind(graph, parsed_files, path, point, *chosen)
    return count


class _SpringHandler:
    def detect(self, dctx: DetectionContext) -> bool:
        return _has_spring_imports(dctx.parsed_files)

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        count = _add_spring_edges(graph, parsed_files, path_set, ctx)
        count += _add_route_handler_edges(graph, parsed_files, ctx)
        return count + _add_bean_method_edges(graph, parsed_files, ctx)


class _JvmAutoconfigHandler:
    """Always-on JVM resource-file consumer edge emitter.

    Runs even when there is no ``org.springframework`` import — Spring
    Boot autoconfig imports + META-INF/services exist in plain JVM libs
    too (e.g. Quarkus/Helidon ship their own). The Spring stereotype
    DI scan above is gated; this scan is not, so an autoconfig-only repo
    still gets the resource → impl edges.
    """

    def detect(self, dctx: DetectionContext) -> bool:
        # Cheap detect: any .java or .kt file in the parse set.
        return any(
            p.file_info.language in ("java", "kotlin")
            for p in dctx.parsed_files.values()
        )

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        # The autoconfig + META-INF block runs inside _add_spring_edges so
        # we don't double-emit. This handler is a no-op stub kept registered
        # so future expansion (e.g. a JVM-only resource consumer that runs
        # in non-Spring repos) has a registration point.
        return 0


HANDLERS: list[FrameworkHandler] = [_SpringHandler()]
