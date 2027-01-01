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

#: The arguments of an annotation, with one inside another: ``@JsonSerialize(using = Y.class)``.
_IN_ANNOTATION = re.compile(rb"@[\w.]+\s*\(((?:\"(?:\\.|[^\"\\\n])*\"|[^()\"]|\([^()]*\))*)\)")
#: A class written as a value, other than to name a logger.
_CLASS_LITERAL = re.compile(
    rb"(?!(?:(?<=getLog\()|(?<=getLogger\())\w+\s*\.\s*class\s*\))\b(\w+)\s*\.\s*class\b"
)
_OWN_CLASS = re.compile(rb"(?:(?<![\w.])|\bthis\s*\.\s*)getClass\s*\(")
#: A whole value: ``"start"``, ``>start<``, ``method: start``.
_VALUE = re.compile(rb"(?m)(?:[\"'>]|[:=][ \t]*)(\w+)(?=[\"'<]|[ \t]*\r?$)")
_ACCESSOR = re.compile(r"(?:get|set|is|has|with)([A-Z]\w*)")
#: The capitals a name starts with, without the one that begins its next word.
_ACRONYM = re.compile(r"[A-Z]+(?![a-z])|[A-Z]")
_GETTER = re.compile(r"(?:get|is)([A-Z]\w*)")
#: Sources of the other JVM languages, which call a Java method by its name alone.
_JVM_SOURCES = (".kt", ".kts", ".groovy", ".gradle", ".scala")
#: Templates, whose expressions write a method or a property bare: ``{{total}}``.
_TEMPLATES = (
    ".ftl", ".ftlh", ".hbs", ".jsp", ".jspx", ".jte", ".mustache", ".peb", ".twig", ".vm", ".xhtml",
)
#: Files that name one as a whole value: markup, configuration, native code (``"progress"``).
_VALUES = (
    ".adoc", ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".html", ".json", ".mm", ".properties",
    ".rs", ".xml", ".yaml", ".yml",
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
        """Those an annotation names: its reader creates one and calls it."""
        return types & {
            name.decode()
            for arguments in _IN_ANNOTATION.findall(blob)
            for name in _CLASS_LITERAL.findall(arguments)
        }

    def bound_by_name(self, nodes: Iterable[str], texts: NameSearch) -> set[str]:
        """Those a file of another kind names: in a source of another JVM language, as a
        whole value (``init-method="start"``), or by the property an accessor stands for
        (``x.size`` in Kotlin, ``@{form.size}`` in a layout). Also those of a type whose
        methods code asks reflection for."""
        listed = {open_only: self._enumerated(texts, open_only) for open_only in (False, True)}
        names = {node: self.members.methods[node]["name"] for node in nodes}
        methods = set(names.values())
        accessors: dict[str, set[str]] = defaultdict(set)
        for name in methods:
            if match := _ACCESSOR.fullmatch(name):
                for its in _properties(match[1]):
                    accessors[its].add(name)
        # A property too short for the search of names may be written anywhere.
        bound = {n for its, all_ in accessors.items() if not searchable_token(its) for n in all_}
        for path, blob, found in texts.files_with(methods | accessors.keys()):
            if path.endswith((*_JVM_SOURCES, *_TEMPLATES, *_VALUES)):
                here = {name.decode() for name in found}
                bound.update(*(accessors.get(name, ()) for name in here))
                if path.endswith(_VALUES):
                    here &= {value.decode() for value in _VALUE.findall(blob)}
                bound |= here & methods
        return {
            node
            for node, name in names.items()
            if name in bound
            or self.members.type_of(node) in listed[self.members.methods[node].get("visibility") == "public"]
        }

    def answers(self, node: str, base: str) -> bool:
        return base in self.members.overridden(node)

    def outside_use(self, node: str) -> str | None:
        """A property no field backs: a serializer or a mapper reads it from any object."""
        data = self.members.methods[node]
        getter = _GETTER.fullmatch(data["name"])
        if (
            getter is None
            or not _is_open(data)
            or self.members.parameters[node]
            or "static" in (data.get("modifiers") or ())
        ):
            return None
        return f"a serializer or a template may read the property '{_properties(getter[1])[0]}'"

    def _enumerated(self, texts: NameSearch, public: bool) -> set[TypeGroup]:
        """The types whose methods, or *public* ones, some code may list and call: any whose class
        is written in a file that lists methods, with what it inherits, and the file's own for
        ``getClass()``. ``getMethods`` lists only public ones."""
        names: set[str] = set()
        own: set[str] = set()
        calls = {"getDeclaredMethods", "getMethods"} if public else {"getDeclaredMethods"}
        for path, blob, _ in texts.files_with(calls):
            if path.endswith(self.members.suffix):
                names.update(name.decode() for name in _CLASS_LITERAL.findall(blob))
                if _OWN_CLASS.search(blob):
                    own.add(path)
        return self.members.named_or_above(names) | self.members.declared_or_below(own)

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
            or owner["name"].endswith(("MBean", "MXBean"))
            or (owner.get("signature") or "").startswith("@interface")
            or java_annotation_caller(data.get("decorators") or (), owner.get("decorators") or ())
            is not None
        )

    def _is_published(self, data: dict, owner: dict) -> bool:
        """Also by the readers the class findings use, which know more ways to publish. An
        application that publishes its jar counts too: its methods have no other sign of use."""
        return self._is_exported(data, owner) or (
            _is_open(data)
            and any(package_of(data["file_path"], roots) is not None for roots in self._published)
        )

    @cached_property
    def _published(self) -> tuple[Mapping[str, str | None], ...]:
        return tuple(read["java"](self.ctx._build_facts) for read in (PUBLISHED_ROOTS, PUBLISHED_APPS))

    def _is_accessor(self, data: dict, owner: dict) -> bool:
        """An accessor of a field of its own file, or of a record's component: a serializer,
        a mapper or the record itself calls it."""
        source = self.ctx._source_map[data["file_path"]]
        name = data["name"]
        if accessor := _ACCESSOR.fullmatch(name):
            fields = "|".join(map(re.escape, _properties(accessor[1])))
            return re.search(rf"\b(?:{fields})\b\s*[=;]".encode(), source) is not None
        record = rf"\brecord\s+{re.escape(owner['name'])}\b[^{{]*\b{re.escape(name)}\s*[,)]"
        return re.search(record.encode(), source) is not None


def _is_open(data: dict) -> bool:
    return data.get("visibility") in ("public", "protected")


def _properties(accessed: str) -> tuple[str, str, str]:
    """What the name after ``get`` is written as. One that starts with an acronym has more than
    one form: ``url`` in Kotlin, ``URL`` to the bean introspector, or a field ``uRL``."""
    start = _ACRONYM.match(accessed)[0]
    return (
        start.lower() + accessed[len(start) :],
        accessed[0].lower() + accessed[1:],
        accessed if len(start) > 1 else accessed[0].lower() + accessed[1:],
    )
