"""Edges across a native-code boundary: a foreign-function declaration to its C/C++ definition.

A C# ``[DllImport]`` method or a Java ``native`` method has no body; the
runtime binds it by name to a C/C++ function. The name is fixed by the
interop ABI, so both ends compute the same key from their parsed symbol and
the declaration gets a ``framework_binds`` edge to every definition with that
key (platform backends often define one export several times, and the loader
binds whichever is built). The file pair gets a ``framework`` edge naming the
functions, so file-keyed consumers see the dependency too.

Each bridge is one :class:`BridgeSpec` row: the language sets on each side and
one key function per side, returning keys most specific first so a JNI
overload binds its own ``__signature`` export before the bare name. Emission,
confidence and provenance (``hint_source="native_bridge:<row>"``) are shared.

Ceiling: a key must be computable from one declaration. A binding named only
by a call argument (``RegisterNatives`` tables, a script engine's
``->Method("name", &fn)``) needs a registration text scan; the first such row
adds one through ``scan_cache`` and keeps this table shape.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Any

from ..resolvers.jvm_gradle import _PACKAGE_RE
from .base import DetectionContext, FrameworkHandler, _add_edge_if_new, add_symbol_edge, source_text

if TYPE_CHECKING:
    import networkx as nx

    from ..models import ParsedFile, Symbol
    from ..resolvers import ResolverContext

_NATIVE_LANGUAGES = frozenset({"c", "cpp"})
_TYPE_KINDS = frozenset({"class", "interface", "enum", "record", "object", "struct"})


class SourceFile:
    """A parsed file and the per-file facts key functions read, each worked out once."""

    def __init__(self, path: str, parsed: ParsedFile, source_map: dict[str, bytes]) -> None:
        self.path = path
        self.parsed = parsed
        self._source_map = source_map

    @cached_property
    def text(self) -> str:
        return source_text(self.path, self.parsed, self._source_map)

    @cached_property
    def jvm_package(self) -> str:
        match = _PACKAGE_RE.search(self.text)
        return match[1] if match else ""

    @cached_property
    def type_parents(self) -> dict[str, str | None]:
        """``{type name: enclosing type}`` for the file's own type declarations."""
        return {s.name: s.parent_name for s in self.parsed.symbols if s.kind in _TYPE_KINDS}

    @cached_property
    def mangled_spans(self) -> list[tuple[int, int]]:
        """Line spans of the C++ namespaces whose functions get a mangled linker name.

        An ``extern "C"`` block keeps C linkage for a namespace it encloses, so a
        file that opens one keeps its namespaced functions. Ceiling: whole-file,
        not per block; the upgrade is ``extern "C"`` spans from the parser.
        """
        if self.parsed.file_info.language != "cpp":
            return []
        spans = [(s.start_line, s.end_line) for s in self.parsed.symbols if s.kind == "module"]
        if not spans:
            return spans
        raw = self._source_map.get(self.path)
        has_c_block = b'extern "C"' in raw if raw is not None else 'extern "C"' in self.text
        return [] if has_c_block else spans

    @cached_property
    def string_constants(self) -> dict[str, str]:
        """``const string Name = "value"`` declarations, by name."""
        return dict(re.findall(r'\bconst\s+string\s+(\w+)\s*=\s*@?"([^"]*)"', self.text))


@dataclass(frozen=True)
class BridgeSpec:
    """One interop ABI: which declarations bind to which definitions, by what key."""

    name: str
    import_languages: frozenset[str]
    export_languages: frozenset[str]
    # (symbol, its file) -> link keys, most specific first; () when it takes no part
    import_keys: Callable[[Symbol, SourceFile], tuple[str, ...]]
    export_keys: Callable[[Symbol, SourceFile], tuple[str, ...]]


# --- P/Invoke --------------------------------------------------------------

# One bracket may hold several attributes: ``[DllImport("x"), SuppressGCTransition]``.
_INTEROP_ATTR_RE = re.compile(
    r"(?:^|[,\s])(?:[\w.:]*[.:])?(?:DllImport|LibraryImport)(?:Attribute)?\s*\("
)
_ENTRY_POINT_RE = re.compile(r"\bEntryPoint\s*=\s*(?P<value>[^,)]+)")
_LIBRARY_ARG_RE = re.compile(r'^\s*(?:@?"(?P<lib>[^"]*)"|(?:[\w.]*\.)?(?P<const>\w+)\s*(?:[,)]|$))')
# Operating-system libraries: a repo function of the same name is never what
# the declaration loads.
_SYSTEM_LIBRARIES = frozenset(
    {
        "advapi32", "bcrypt", "comctl32", "comdlg32", "crypt32", "d3d11", "d3d12",
        "d3dcompiler_47", "dbghelp", "dwmapi", "dxgi", "gdi32", "imm32",
        "kernel32", "kernelbase", "msvcrt", "ntdll", "ole32", "oleaut32", "opengl32",
        "psapi", "secur32", "setupapi", "shcore", "shell32", "ucrtbase", "user32",
        "uxtheme", "winhttp", "wininet", "winmm", "ws2_32", "xinput1_4",
        "c", "dl", "m", "pthread", "system", "objc", "x11",
        "android", "corefoundation", "uikit", "appkit",
    }
)  # fmt: skip


def _library_stem(literal: str) -> str:
    """``/usr/lib/libc.so.6`` -> ``c``; ``User32.dll`` -> ``user32``."""
    stem = literal.replace("\\", "/").rsplit("/", 1)[-1].lower()
    stem = re.sub(r"\.(dll|so(\.\d+)*|dylib|framework)$", "", stem)
    return stem[3:] if stem.startswith("lib") and len(stem) > 3 else stem


def _library_literal(args: str, file: SourceFile) -> str | None:
    """The library a declaration loads: its string literal, or a same-file string constant."""
    match = _LIBRARY_ARG_RE.match(args)
    if match is None or match["lib"] is not None:
        return match["lib"] if match else None
    # Ceiling: a constant declared in another file stays unknown and is matched by name.
    return file.string_constants.get(match["const"])


def _is_system_library(literal: str | None) -> bool:
    return literal is not None and (
        _library_stem(literal) in _SYSTEM_LIBRARIES or literal.lower().startswith("api-ms-win-")
    )


def _pinvoke_import_keys(sym: Symbol, file: SourceFile) -> tuple[str, ...]:
    if sym.kind != "method":
        return ()
    for decorator in sym.decorators:
        match = _INTEROP_ATTR_RE.search(decorator)
        if match is None:
            continue
        args = _balanced_args(decorator, match.end())
        if _is_system_library(_library_literal(args, file)):
            return ()
        entry = _ENTRY_POINT_RE.search(args)
        if entry is None:
            return (sym.name,)
        # An entry point given by a constant or an ordinal names no function here.
        value = entry["value"].strip()
        literal = re.fullmatch(r'@?"([A-Za-z_]\w*)"', value)
        return (literal[1],) if literal else ()
    return ()


def _balanced_args(text: str, start: int) -> str:
    """The argument text from *start* to its closing parenthesis."""
    depth = 1
    for i in range(start, len(text)):
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        if depth == 0:
            return text[start:i]
    return text[start:]


def _c_function_keys(sym: Symbol, file: SourceFile) -> tuple[str, ...]:
    # A ``static`` function (``private``) has internal linkage, and a namespaced C++
    # one a mangled linker name: no loader binds either by its bare name.
    if sym.kind != "function" or sym.is_declaration or sym.visibility == "private":
        return ()
    if any(start <= sym.start_line <= end for start, end in file.mangled_spans):
        return ()
    return (sym.name,)


# --- JNI -------------------------------------------------------------------

_JAVA_PRIMITIVES = {
    "boolean": "Z", "byte": "B", "char": "C", "short": "S",
    "int": "I", "long": "J", "float": "F", "double": "D",
}  # fmt: skip
_KOTLIN_PRIMITIVES = {name.capitalize(): code for name, code in _JAVA_PRIMITIVES.items()}
_KOTLIN_PRIMITIVE_ARRAYS = {f"{name}Array": f"[{code}" for name, code in _KOTLIN_PRIMITIVES.items()}
# The class a nullable or generic Kotlin primitive boxes to, where its name differs.
_KOTLIN_BOXED = {"Int": "Integer", "Char": "Character", "Any": "Object"}
# The overload signature starts with a type descriptor (``[A-Z]``, ``_3`` for an
# array, or nothing); ``__`` before ``1`` or ``0`` is a name's own escaped ``_``.
_JNI_SIGNATURE_SPLIT_RE = re.compile(r"__(?=[A-Z]|_3|$)")


def _jni_mangle(text: str) -> str:
    """JNI's escape of a Java name: ``_1`` for ``_``, ``_0xxxx`` for non-ASCII, ``/`` to ``_``."""
    out = []
    for ch in text:
        if ch.isascii() and ch.isalnum():
            out.append(ch)
        elif ch in "./":
            out.append("_")
        elif ch == "_":
            out.append("_1")
        elif ch == ";":
            out.append("_2")
        elif ch == "[":
            out.append("_3")
        else:
            out.append(f"_0{ord(ch):04x}")
    return "".join(out)


def _jni_unmangle(text: str) -> str:
    """Inverse of :func:`_jni_mangle` for a signature suffix, ``_`` read back as ``/``."""
    out = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch != "_":
            out.append(ch)
        elif text[i + 1 : i + 2] in ("1", "2", "3"):
            out.append({"1": "_", "2": ";", "3": "["}[text[i + 1]])
            i += 1
        elif re.fullmatch(r"0[0-9a-fA-F]{4}", text[i + 1 : i + 6]):
            out.append(chr(int(text[i + 2 : i + 6], 16)))
            i += 5
        else:
            out.append("/")
        i += 1
    return "".join(out)


def _descriptor_tokens(descriptor: str) -> list[str]:
    """``[ILjava/lang/String;`` -> ``["[I", "String"]``: classes by simple name."""
    tokens: list[str] = []
    i = 0
    while i < len(descriptor):
        dims = 0
        while i < len(descriptor) and descriptor[i] == "[":
            dims, i = dims + 1, i + 1
        if i >= len(descriptor):
            break
        if descriptor[i] == "L":
            end = descriptor.find(";", i)
            end = len(descriptor) if end < 0 else end
            base = descriptor[i + 1 : end].rsplit("/", 1)[-1].rsplit("$", 1)[-1]
            i = end + 1
        else:
            base, i = descriptor[i], i + 1
        tokens.append("[" * dims + base)
    return tokens


def _split_params(params: str) -> list[str]:
    parts, depth, start = [], 0, 0
    for i, ch in enumerate(params):
        if ch in "<([":
            depth += 1
        elif ch in ">)]" and params[i - 1 : i + 1] != "->":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(params[start:i])
            start = i + 1
    parts.append(params[start:])
    return [p.strip() for p in parts if p.strip()]


def _simple_name(written: str) -> str:
    return re.sub(r"<.*>", "", written).strip().rsplit(".", 1)[-1]


def _kotlin_token(written: str, boxed: bool = False) -> str:
    written = written.strip()
    nullable = written.endswith("?")
    written = written.rstrip("?")
    if written.startswith("Array<"):
        element = re.sub(r"^(?:out|in)\s+", "", written[6:-1].strip())
        return "[" + _kotlin_token(element, boxed=True)
    if written in _KOTLIN_PRIMITIVE_ARRAYS:
        return _KOTLIN_PRIMITIVE_ARRAYS[written]
    base = _simple_name(written)
    if base in _KOTLIN_PRIMITIVES and not (boxed or nullable):
        return _KOTLIN_PRIMITIVES[base]
    return _KOTLIN_BOXED.get(base, base)


def _param_token(param: str, kotlin: bool) -> str:
    if kotlin:
        name, _, written = param.partition(":")
        token = _kotlin_token(written)
        # ``vararg x: Int`` compiles to an ``IntArray``, ``vararg x: Foo`` to a ``Foo[]``.
        return "[" + token if re.search(r"\bvararg\b", name) else token
    written = re.sub(r"@\w+(\([^)]*\))?|\bfinal\b", "", param).strip()
    dims = written.count("[]") + written.count("...")
    written = re.sub(r"\[\]|\.\.\.", " ", written).strip()
    base = _simple_name(written.rsplit(None, 1)[0] if " " in written else written)
    return "[" * dims + _JAVA_PRIMITIVES.get(base, base)


def _owner_chain(sym: Symbol, file: SourceFile) -> list[str] | None:
    """Enclosing class names, outermost first, from the file's own type symbols."""
    parents = file.type_parents
    chain: list[str] = []
    owner = sym.parent_name
    while owner is not None and owner not in chain:
        chain.append(owner)
        owner = parents.get(owner)
    return chain[::-1] or None


def _jni_import_keys(sym: Symbol, file: SourceFile) -> tuple[str, ...]:
    kotlin = sym.language == "kotlin"
    if ("external" if kotlin else "native") not in sym.modifiers:
        return ()
    chain = _owner_chain(sym, file)
    if chain is None:
        if not kotlin:
            return ()
        # A top-level Kotlin function compiles onto the file's ``<Stem>Kt`` class.
        stem = file.path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        chain = [stem[:1].upper() + stem[1:] + "Kt"]
    package = file.jvm_package
    owner = (package + "." if package else "") + "$".join(chain)
    short = f"Java_{_jni_mangle(owner)}_{_jni_mangle(sym.name)}"
    open_paren = sym.signature.find("(")
    params = _balanced_args(sym.signature, open_paren + 1) if open_paren >= 0 else ""
    tokens = [_param_token(p, kotlin) for p in _split_params(params)]
    return (f"{short}({','.join(tokens)})", short)


def _jni_export_keys(sym: Symbol, file: SourceFile) -> tuple[str, ...]:
    if not sym.name.startswith("Java_") or not _c_function_keys(sym, file):
        return ()
    split = _JNI_SIGNATURE_SPLIT_RE.search(sym.name)
    if split is None:
        return (sym.name,)
    # A signed export answers its own overload only: the JVM never looks it up by the bare name.
    short, signature = sym.name[: split.start()], sym.name[split.end() :]
    return (f"{short}({','.join(_descriptor_tokens(_jni_unmangle(signature)))})",)


PINVOKE = BridgeSpec(
    name="pinvoke",
    import_languages=frozenset({"csharp"}),
    export_languages=_NATIVE_LANGUAGES,
    import_keys=_pinvoke_import_keys,
    export_keys=_c_function_keys,
)
JNI = BridgeSpec(
    name="jni",
    import_languages=frozenset({"java", "kotlin"}),
    export_languages=_NATIVE_LANGUAGES,
    import_keys=_jni_import_keys,
    export_keys=_jni_export_keys,
)
BRIDGES: tuple[BridgeSpec, ...] = (PINVOKE, JNI)


# --- the handler -------------------------------------------------------------


def _languages(parsed_files: dict[str, Any]) -> set[str]:
    return {p.file_info.language for p in parsed_files.values()}


def _active(languages: set[str]) -> list[BridgeSpec]:
    return [
        spec
        for spec in BRIDGES
        if languages & spec.import_languages and languages & spec.export_languages
    ]


def _definitions(
    spec: BridgeSpec, parsed_files: dict[str, Any], source_map: dict
) -> dict[str, list[tuple[str, Symbol]]]:
    """``{key: [(file, definition), ...]}`` over the export side of *spec*."""
    definitions: dict[str, list[tuple[str, Symbol]]] = defaultdict(list)
    for path, parsed in parsed_files.items():
        if parsed.file_info.language in spec.export_languages:
            file = SourceFile(path, parsed, source_map)
            for sym in parsed.symbols:
                for key in spec.export_keys(sym, file):
                    definitions[key].append((path, sym))
    return definitions


def _bindings(
    spec: BridgeSpec, parsed_files: dict[str, Any], source_map: dict, definitions: dict
) -> Iterator[tuple[str, Symbol, str, Symbol]]:
    """``(decl file, declaration, def file, definition)`` for every binding of *spec*."""
    for path, parsed in parsed_files.items():
        if parsed.file_info.language not in spec.import_languages:
            continue
        file = SourceFile(path, parsed, source_map)
        for sym in parsed.symbols:
            keys = spec.import_keys(sym, file)
            targets = next((definitions[k] for k in keys if k in definitions), ())
            for def_path, definition in targets:
                yield path, sym, def_path, definition


def _bridge_edges(
    graph: nx.DiGraph, spec: BridgeSpec, parsed_files: dict[str, Any], source_map: dict
) -> int:
    definitions = _definitions(spec, parsed_files, source_map)
    if not definitions:
        return 0
    hint = f"native_bridge:{spec.name}"
    count = 0
    file_names: dict[tuple[str, str], set[str]] = defaultdict(set)
    for path, sym, def_path, definition in _bindings(spec, parsed_files, source_map, definitions):
        count += add_symbol_edge(graph, sym.id, definition.id, hint_source=hint)
        file_names[(path, def_path)].add(definition.name)
    for (source, target), names in file_names.items():
        count += _add_edge_if_new(graph, source, target, sorted(names))
    return count


class _NativeBridgeHandler:
    def detect(self, dctx: DetectionContext) -> bool:
        return bool(_active(_languages(dctx.parsed_files)))

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        source_map = getattr(ctx, "source_map", None) or {}
        return sum(
            _bridge_edges(graph, spec, parsed_files, source_map)
            for spec in _active(_languages(parsed_files))
        )


HANDLERS: list[FrameworkHandler] = [_NativeBridgeHandler()]
