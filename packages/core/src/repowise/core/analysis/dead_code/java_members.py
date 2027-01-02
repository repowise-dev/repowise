"""The Java types of a graph, and which methods can only be removed together."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Iterable
from collections.abc import Set as AbstractSet
from functools import cached_property

from ...ingestion.lang_helpers.anonymous_classes import is_anonymous_scope
from ...ingestion.type_names import bare_type_name
from .jvm_reachability import annotation_names
from .method_families import MethodFamilies, TypeGroup, last_name

#: The ordinal of a second anonymous class of one supertype: ``Handler$2``.
_ORDINAL = re.compile(r"\$\d+\Z")
_ANNOTATION = re.compile(r"@[\w.]+(?:\([^()]*\))?\s*")
#: Every type has these, so an interface that declares one leaves nothing to implement.
_OF_OBJECT = frozenset({"equals", "hashCode", "toString"})
#: A type variable and its dimensions: ``T``, ``T[]``.
_TYPE_VARIABLE = re.compile(r"[A-Z][A-Z0-9]?((?:\[\])*)")
_PACKAGE = re.compile(rb"(?m)(?:^|\*/)[^\S\n]*package\s+([\w.]+)")
_NOT_CODE = re.compile(r"\"(?:\\.|[^\"\\\n])*\"|/\*.*?(?:\*/|\Z)|//[^\n]*", re.DOTALL)
_BRACKETS = re.compile(r"\[\s*\]")


class JavaMembers(MethodFamilies):
    """The Java types of one graph and what relates their methods."""

    language = "java"
    suffix = ".java"

    def bases(self, node: str) -> set[str]:
        """Also the members a method of an anonymous class answers, and the enum's own
        method for one in the body of a constant."""
        data = self.methods[node]
        if is_anonymous_scope(self.language, data.get("parent_name")):
            base = last_name(_ORDINAL.sub("", data["parent_name"]))
            groups = self._by_type_name.get(base, set())
            groups = groups.union(*map(self.above, groups))
            return {m for one in groups for m in self._by_name.get((one, data["name"]), ())}
        found = super().bases(node)
        return found | self._in_type_itself(node) if self._in_constant(node) else found

    def _in_constant(self, node: str) -> bool:
        """Whether *node* stands in the body of an enum constant (``START { ... }``)."""
        data = self.methods[node]
        scope = node.removeprefix(data["file_path"]).partition("(")[0].split("::")[-2]
        return scope != last_name(data.get("parent_name"))

    def _in_type_itself(self, node: str) -> set[str]:
        """The namesakes of *node* in its type, without those in the body of a constant."""
        named = self._by_name.get((self.type_of(node), self.methods[node]["name"]), set())
        return {m for m in named if not self._in_constant(m)}

    def named_or_above(self, names: Iterable[str]) -> set[TypeGroup]:
        """The types of these *names* and every type above one."""
        named = {group for name in names for group in self._by_type_name.get(name, ())}
        return named.union(*map(self.above, named))

    def declared_or_below(self, paths: AbstractSet[str]) -> set[TypeGroup]:
        """The types the files *paths* declare and every type below one."""
        declared = {(node,) for (path, _), nodes in self._types.items() if path in paths for node in nodes}
        return declared.union(*map(self.below, declared))

    # -- what is removed together -----------------------------------------

    def overridden(self, node: str) -> set[str]:
        """The methods above *node* that it overrides, as far as the parameters tell."""
        if not self._dispatched(node):
            return set()
        name = self.methods[node]["name"]
        above = {
            m for one in self.above(self.type_of(node)) for m in self._by_name.get((one, name), ())
        }
        if self._in_constant(node):
            above |= self._in_type_itself(node)
        return {m for m in above if self._answers(node, m)}

    def _answers(self, node: str, base: str) -> bool:
        """Whether *node*, in a type below that of *base*, has its signature and can see it."""
        return (
            self._dispatched(base)
            and _fits(self.parameters[node], self.parameters[base])
            and (
                self.methods[base].get("visibility") != "internal"
                or self._package(node) == self._package(base)
            )
        )

    def _package(self, node: str) -> bytes:
        found = _PACKAGE.search(self._sources.get(self.methods[node]["file_path"], b""))
        return found[1] if found else b""

    @cached_property
    def _overriders(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = defaultdict(set)
        for node in self.methods:
            if self.type_of(node):
                for base in self.overridden(node):
                    out[base].add(node)
        return out

    def overriders(self, node: str) -> set[str]:
        """Every method below *node* that overrides it."""
        return self._overriders.get(node, set())

    def removable(self, node: str) -> bool:
        """Whether what has to go together with *node* is known, and is one declaration with
        its overrides: a method that answers two interfaces, or one that a base class answers
        for a type below it, belongs to more."""
        if not self._dispatched(node):
            return True
        count = len(self.parameters[node])
        above, below = self.overridden(node), self.overriders(node)
        if "Override" in annotation_names(self.methods[node]) and not above:
            return False
        if sum(not self.overridden(base) for base in above) > 1:
            return False
        group = self.type_of(node)
        types = {group} | self.above(group) | self.below(group)
        linked = self.bases(node) | (self._in_type_itself(node) if len(types) > 1 else set())
        # A base of another shape, a sibling interface, or a second method that fits.
        if any(
            len(self.parameters[other]) == count and self._dispatched(other)
            for other in linked - above - below - {node}
        ):
            return False
        return all(self._graph.nodes[t].get("language") == self.language for one in types for t in one)

    def may_be_a_lambda(self, node: str) -> bool:
        """Whether *node* is the one abstract method of an interface, its own or one below
        it, which a lambda can implement with no name written."""
        group = self.type_of(node)
        if not self._is_interface(group) or not self._is_abstract(node):
            return False
        mine = self._key(node)
        types = (group, *self.below(group))
        return any(self._left_open[one] <= {mine} for one in types if one in self._left_open)

    @cached_property
    def _left_open(self) -> dict[TypeGroup, set[tuple[str, int]]]:
        """``interface -> what it surely leaves to implement``. A method with a default of as
        many parameters is left out: that one may be its body, or an overload."""
        out: dict[TypeGroup, set[tuple[str, int]]] = {}
        for group in filter(self._is_interface, set().union(*self._by_type_name.values())):
            open_, done = set(), set()
            for one in (group, *self.above(group)):
                for node in self._in_type.get(one, ()):
                    (open_ if self._is_abstract(node) else done).add(self._key(node))
            out[group] = {key for key in open_ - done if key[0] not in _OF_OBJECT}
        return out

    def _key(self, node: str) -> tuple[str, int]:
        return self.methods[node]["name"], len(self.parameters[node])

    @cached_property
    def _in_type(self) -> dict[TypeGroup, list[str]]:
        out: dict[TypeGroup, list[str]] = defaultdict(list)
        for node in self.methods:
            out[self.type_of(node)].append(node)
        return out

    def _is_interface(self, group: TypeGroup) -> bool:
        return bool(group) and self._graph.nodes[group[0]].get("kind") == "interface"

    def _is_abstract(self, node: str) -> bool:
        """Whether the interface method *node* has no body."""
        return {"default", "static", "private"}.isdisjoint(self.methods[node].get("modifiers") or ())

    def _dispatched(self, node: str) -> bool:
        data = self.methods[node]
        return data.get("visibility") != "private" and "static" not in (data.get("modifiers") or ())

    @cached_property
    def parameters(self) -> dict[str, tuple[str, ...]]:
        """The bare type of each parameter of each method."""
        signatures = {node: data.get("signature") or "" for node, data in self.methods.items()}
        return {
            node: tuple(_parameter_types(_NOT_CODE.sub(" ", text).partition("(")[2].rpartition(")")[0]))
            for node, text in signatures.items()
        }


def _parameter_types(text: str) -> list[str]:
    """``Box this, final Map<K, V> m, int... n`` -> ``["Map", "int[]"]``."""
    out: list[str] = []
    for one in _top_level(_ANNOTATION.sub("", text)):
        plain = _BRACKETS.sub("[]", one.replace("...", "[] "))
        *kind, name = [w for w in plain.replace("[]", " ").split() if w != "final"] or [""]
        if name and name.rpartition(".")[2] != "this":
            out.append(bare_type_name(" ".join(kind) or name) + "[]" * plain.count("[]"))
    return out


def _top_level(text: str) -> list[str]:
    """*text* without type arguments, split at its commas."""
    parts, depth = [""], 0
    for char in text:
        depth += char == "<"
        if depth == 0 and char == ",":
            parts.append("")
        elif depth == 0:
            parts[-1] += char
        depth -= char == ">"
    return parts


def _fits(override: Collection[str], base: Collection[str]) -> bool:
    """Whether parameters of the types *override* can answer those of *base*, where a type
    variable of a generic base stands for any type."""
    return len(override) == len(base) and all(
        mine == its or ((any_ := _TYPE_VARIABLE.fullmatch(its)) and mine.endswith(any_[1]))
        for mine, its in zip(override, base, strict=True)
    )
