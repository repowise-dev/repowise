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
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, Any

from ..resolvers.jvm_gradle import _PACKAGE_RE
from .base import DetectionContext, FrameworkHandler, _add_edge_if_new, add_symbol_edge, source_text

if TYPE_CHECKING:
    import networkx as nx

    from ..models import ParsedFile, Symbol
    from ..resolvers import ResolverContext

_NATIVE_LANGUAGES = frozenset({"c", "cpp"})


@dataclass(frozen=True)
class BridgeSpec:
    """One interop ABI: which declarations bind to which definitions, by what key."""

    name: str
    import_languages: frozenset[str]
    export_languages: frozenset[str]
    # (declaration, its file, the file's text on demand) -> keys, most specific first
    import_keys: Callable[[Symbol, ParsedFile, Callable[[], str]], tuple[str, ...]]
    export_keys: Callable[[Symbol], tuple[str, ...]]


# --- P/Invoke --------------------------------------------------------------

# One bracket may hold several attributes: ``[DllImport("x"), SuppressGCTransition]``.
_INTEROP_ATTR_RE = re.compile(
    r"(?:^|[,\s])(?:[\w.]*\.)?(?:DllImport|LibraryImport)(?:Attribute)?\s*\("
)
_ENTRY_POINT_RE = re.compile(r"\bEntryPoint\s*=\s*(?P<value>[^,)]+)")
_LIBRARY_ARG_RE = re.compile(r'^\s*@?"(?P<lib>[^"]*)"')
# Operating-system libraries: a repo function of the same name is never what
# the declaration loads.
_SYSTEM_LIBRARIES = frozenset(
    {
        "advapi32", "bcrypt", "comctl32", "comdlg32", "crypt32", "d3d11", "d3d12",
        "d3dcompiler_47", "dbghelp", "dwmapi", "dxgi", "gdi32", "hid", "imm32",
        "kernel32", "kernelbase", "msvcrt", "ntdll", "ole32", "oleaut32", "opengl32",
        "psapi", "secur32", "setupapi", "shcore", "shell32", "ucrtbase", "user32",
        "uxtheme", "version", "winhttp", "wininet", "winmm", "ws2_32", "xinput1_4",
        "c", "dl", "m", "pthread", "rt", "system", "objc", "gl", "egl", "x11",
        "android", "log", "corefoundation", "foundation", "uikit", "appkit",
    }
)  # fmt: skip


def _library_stem(literal: str) -> str:
    """``/usr/lib/libc.so.6`` -> ``c``; ``User32.dll`` -> ``user32``."""
    stem = literal.replace("\\", "/").rsplit("/", 1)[-1].lower()
    stem = re.sub(r"\.(dll|so(\.\d+)*|dylib|framework)$", "", stem)
    return stem[3:] if stem.startswith("lib") and len(stem) > 3 else stem


def _pinvoke_import_keys(
    sym: Symbol, _parsed: ParsedFile, _text: Callable[[], str]
) -> tuple[str, ...]:
    if sym.kind != "method":
        return ()
    for decorator in sym.decorators:
        match = _INTEROP_ATTR_RE.search(decorator)
        if match is None:
            continue
        args = _balanced_args(decorator, match.end())
        library = _LIBRARY_ARG_RE.match(args)
        if library is not None and (
            _library_stem(library["lib"]) in _SYSTEM_LIBRARIES
            or library["lib"].lower().startswith("api-ms-win-")
        ):
            return ()
        entry = _ENTRY_POINT_RE.search(args)
        if entry is None:
            return (sym.name,)
        # An entry point given by a constant or an ordinal names no function here.
        value = entry["value"].strip()
        return (value[1:-1],) if re.fullmatch(r'"[A-Za-z_]\w*"', value) else ()
    return ()


def _balanced_args(text: str, start: int) -> str:
    """The argument text from *start* to its closing parenthesis."""
    depth = 1
    for i in range(start, len(text)):
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        if depth == 0:
            return text[start:i]
    return text[start:]


def _c_function_keys(sym: Symbol) -> tuple[str, ...]:
    if sym.kind != "function" or sym.is_declaration:
        return ()
    return (sym.name,)


# --- JNI -------------------------------------------------------------------

_JNI_PRIMITIVES = {
    "boolean": "Z", "byte": "B", "char": "C", "short": "S",
    "int": "I", "long": "J", "float": "F", "double": "D",
    "Boolean": "Z", "Byte": "B", "Char": "C", "Short": "S",
    "Int": "I", "Long": "J", "Float": "F", "Double": "D",
}  # fmt: skip
_KOTLIN_PRIMITIVE_ARRAYS = {
    f"{name}Array": f"[{code}" for name, code in _JNI_PRIMITIVES.items() if name[0].isupper()
}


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
        elif text[i + 1 : i + 2] == "0" and len(text) >= i + 6:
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
        elif ch in ">)]":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(params[start:i])
            start = i + 1
    parts.append(params[start:])
    return [p.strip() for p in parts if p.strip()]


def _param_token(param: str, kotlin: bool) -> str:
    if kotlin:
        written = param.split(":", 1)[-1].strip().rstrip("?")
        if written.startswith("Array<"):
            element = re.sub(r"^(?:out|in)\s+", "", written[6:-1].strip())
            return "[" + _param_token("_: " + element, True)
        if written in _KOTLIN_PRIMITIVE_ARRAYS:
            return _KOTLIN_PRIMITIVE_ARRAYS[written]
    else:
        written = re.sub(r"@\w+(\([^)]*\))?|\bfinal\b", "", param).strip()
        written = written.rsplit(None, 1)[0] if " " in written else written
        written = written.replace("...", "[]")
    dims = written.count("[]")
    base = re.sub(r"<.*>", "", written.replace("[]", "")).strip().rsplit(".", 1)[-1]
    if kotlin and base == "Any":
        base = "Object"
    return "[" * dims + _JNI_PRIMITIVES.get(base, base)


def _owner_chain(sym: Symbol, parsed: ParsedFile) -> list[str] | None:
    """Enclosing class names, outermost first, from the file's own type symbols."""
    parents = {
        s.name: s.parent_name
        for s in parsed.symbols
        if s.kind in ("class", "interface", "enum", "record", "object", "struct")
    }
    chain: list[str] = []
    owner = sym.parent_name
    while owner is not None and owner not in chain:
        chain.append(owner)
        owner = parents.get(owner)
    return chain[::-1] or None


def _jni_import_keys(sym: Symbol, parsed: ParsedFile, text: Callable[[], str]) -> tuple[str, ...]:
    kotlin = sym.language == "kotlin"
    if ("external" if kotlin else "native") not in sym.modifiers:
        return ()
    chain = _owner_chain(sym, parsed)
    if chain is None:
        if not kotlin:
            return ()
        # A top-level Kotlin function compiles onto the file's ``<Stem>Kt`` class.
        stem = parsed.file_info.path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        chain = [stem[:1].upper() + stem[1:] + "Kt"]
    package = _PACKAGE_RE.search(text())
    owner = (package[1] + "." if package else "") + "$".join(chain)
    short = f"Java_{_jni_mangle(owner)}_{_jni_mangle(sym.name)}"
    params = sym.signature.partition("(")[2].rpartition(")")[0]
    tokens = [_param_token(p, kotlin) for p in _split_params(params)]
    return (f"{short}({','.join(tokens)})", short)


def _jni_export_keys(sym: Symbol) -> tuple[str, ...]:
    if not sym.name.startswith("Java_") or not _c_function_keys(sym):
        return ()
    # ``__`` only ever separates the overload signature: a name's own ``_`` is ``_1``.
    short, _, signature = sym.name.partition("__")
    if not signature:
        return (short,)
    return (f"{short}({','.join(_descriptor_tokens(_jni_unmangle(signature)))})", short)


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


def _bridge_edges(
    graph: nx.DiGraph, spec: BridgeSpec, parsed_files: dict[str, Any], source_map: dict
) -> int:
    definitions: dict[str, list[tuple[str, Symbol]]] = defaultdict(list)
    for path, parsed in parsed_files.items():
        if parsed.file_info.language in spec.export_languages:
            for sym in parsed.symbols:
                for key in spec.export_keys(sym):
                    definitions[key].append((path, sym))
    if not definitions:
        return 0

    hint = f"native_bridge:{spec.name}"
    count = 0
    file_names: dict[tuple[str, str], set[str]] = defaultdict(set)
    for path, parsed in parsed_files.items():
        if parsed.file_info.language not in spec.import_languages:
            continue
        text = cache(lambda path=path, parsed=parsed: source_text(path, parsed, source_map))
        for sym in parsed.symbols:
            keys = spec.import_keys(sym, parsed, text)
            targets = next((definitions[k] for k in keys if k in definitions), ())
            for def_path, definition in targets:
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
