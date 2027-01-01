"""What may run a Java method with no call written, for the unused-method pass."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from functools import cached_property

from ..published_packages import PUBLISHED_APPS, PUBLISHED_ROOTS, package_of
from .contract_methods import JAVA_BUILTIN_MEMBERS, is_contract_method
from .decorator_rules import java_annotation_caller
from .java_members import JavaMembers
from .jvm_reachability import is_framework_handler, is_named_bean
from .mentions import searchable_token
from .method_families import TypeGroup
from .method_mentions import NameSearch
from .method_rules import MethodRules
from .symbol_rules import _ENTRY_POINT_SYMBOL_NAMES

#: ``@JsonSerialize(using = Y.class)``: the annotation's reader creates and calls a ``Y``.
_IN_ANNOTATION = re.compile(rb"@[\w.]+\s*\([^()]*?\b(\w+)\.class\b")
#: ``Y.class.getDeclaredMethods()``: what follows may call each of them.
_ENUMERATED = re.compile(rb"\b(\w+)\.class\s*\.\s*get(?:Declared)?Methods\b")
#: A whole value: ``"start"``, ``>start<``, ``method: start``.
_VALUE = re.compile(rb"(?m)(?:[\"'>]|[:=][ \t]*)(\w+)(?=[\"'<]|[ \t]*\r?$)")
_ACCESSOR = re.compile(r"(?:get|set|is|has|with)([A-Z]\w*)")
_GETTER = re.compile(r"(?:get|is)([A-Z]\w*)")
#: Sources of the other JVM languages, which call a Java method by its name alone.
_JVM_SOURCES = (".kt", ".kts", ".groovy", ".gradle", ".scala")
#: Files that bind a method or a property by its bare name: markup, templates, configuration.
_BINDINGS = (
    *_JVM_SOURCES, ".adoc", ".ftl", ".ftlh", ".html", ".json", ".jsp", ".jspx", ".mustache",
    ".properties", ".vm", ".xhtml", ".xml", ".yaml", ".yml",
)  # fmt: skip


class JavaMethods(MethodRules):
    families = JavaMembers
    lookups = frozenset({
        "findMethod", "getDeclaredMethod", "getDeclaredMethods", "getMethod", "getMethods",
        "invokeMethod",
    })  # fmt: skip
    collects = frozenset({"add", "addAll", "addFirst", "addLast", "offer", "push", "put", "putIfAbsent"})
    built_start = re.compile(rb"\"(\w{2,})(?:%s|\"\s*\+)")
    built_end = re.compile(rb"(?:%s|\+\s*\")(\w{3,})\"")
    skips_local_types = True
    lists_families_once = True
    members: JavaMembers

    def is_held(self, node: str) -> bool:
        data = self.members.methods[node]
        owner = self.graph.nodes[self.members.owner(node)]
        return (
            self._is_named_by_a_host(data, owner)
            or self._has_outside_base(node)
            or self._is_published(data, owner)
            or self._is_accessor(data, owner)
            or self.members.may_be_a_lambda(node)
            or not self.members.removable(node)
        )

    def called_types(self, blob: bytes, types: AbstractSet[str]) -> AbstractSet[str]:
        return types & {name.decode() for name in _IN_ANNOTATION.findall(blob)}

    def bound_by_name(self, nodes: Iterable[str], texts: NameSearch) -> set[str]:
        """Those a file of another kind names: in a source of another JVM language, as a
        whole value (``init-method="start"``), or by the property an accessor stands for
        (``x.size`` in Kotlin, ``@{form.size}`` in a layout). Also those of a type whose
        methods code asks reflection for."""
        listed = self._enumerated(texts)
        names = {node: self.members.methods[node]["name"] for node in nodes}
        methods = set(names.values())
        accessors: dict[str, set[str]] = defaultdict(set)
        for name in methods:
            if match := _ACCESSOR.fullmatch(name):
                accessors[_property(match[1])].add(name)
        # A property too short for the search of names may be written anywhere.
        bound = {n for its, all_ in accessors.items() if not searchable_token(its) for n in all_}
        for path, blob, found in texts.files_with(methods | accessors.keys()):
            if path.endswith(_BINDINGS):
                here = {name.decode() for name in found}
                bound.update(*(accessors.get(name, ()) for name in here))
                if not path.endswith(_JVM_SOURCES):
                    here &= {value.decode() for value in _VALUE.findall(blob)}
                bound |= here & methods
        return {
            node for node, name in names.items() if name in bound or self.members.type_of(node) in listed
        }

    def answers(self, node: str, base: str) -> bool:
        return base in self.members.overridden(node)

    def outside_use(self, node: str) -> str | None:
        """A module whose application publishes its jar, as the class findings ask it, and a
        property no field backs: a serializer or a mapper reads it from any object it is given."""
        data = self.members.methods[node]
        if not _is_open(data):
            return None
        if app := package_of(data["file_path"], self._apps):
            return f"the build publishes this module ('{app}')"
        getter = _GETTER.fullmatch(data["name"])
        if getter and not self.members.parameters[node] and "static" not in (data.get("modifiers") or ()):
            return f"a serializer or a template may read the property '{_property(getter[1])}'"
        return None

    def _enumerated(self, texts: NameSearch) -> set[TypeGroup]:
        """The types some code asks for all their methods, and the types they inherit from."""
        names = {
            name.decode()
            for path, blob, _ in texts.files_with({"getMethods", "getDeclaredMethods"})
            if path.endswith(self.members.suffix)
            for name in _ENUMERATED.findall(blob)
        }
        return self.members.named_or_above(names)

    def _is_named_by_a_host(self, data: dict, owner: dict) -> bool:
        """A method the JVM or a framework finds by its declaration."""
        name = data["name"]
        return (
            "native" in (data.get("modifiers") or ())
            or name in _ENTRY_POINT_SYMBOL_NAMES
            or name in JAVA_BUILTIN_MEMBERS
            or is_contract_method(name, "method", "java")
            or is_framework_handler(data)
            or is_named_bean(owner)
            or (owner.get("signature") or "").startswith("@interface")
            or java_annotation_caller(data.get("decorators") or (), owner.get("decorators") or ())
            is not None
        )

    def _is_published(self, data: dict, owner: dict) -> bool:
        """Also by the reader the class findings use, which knows more ways to publish."""
        return self._is_exported(data, owner) or (
            _is_open(data) and package_of(data["file_path"], self._packages) is not None
        )

    @cached_property
    def _packages(self) -> Mapping[str, str | None]:
        return PUBLISHED_ROOTS["java"](self.ctx._build_facts)

    @cached_property
    def _apps(self) -> Mapping[str, str | None]:
        return PUBLISHED_APPS["java"](self.ctx._build_facts)

    def _is_accessor(self, data: dict, owner: dict) -> bool:
        """An accessor of a field of its own file, or of a record's component: a serializer,
        a mapper or the record itself calls it."""
        source = self.ctx._source_map[data["file_path"]]
        name = data["name"]
        if accessor := _ACCESSOR.fullmatch(name):
            field = _property(accessor[1])
            return re.search(rf"\b{re.escape(field)}\b\s*[=;]".encode(), source) is not None
        record = rf"\brecord\s+{re.escape(owner['name'])}\b[^{{]*\b{re.escape(name)}\s*[,)]"
        return re.search(record.encode(), source) is not None


def _is_open(data: dict) -> bool:
    return data.get("visibility") in ("public", "protected")


def _property(accessed: str) -> str:
    return accessed[0].lower() + accessed[1:]
