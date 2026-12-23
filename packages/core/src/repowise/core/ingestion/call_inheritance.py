"""Class-hierarchy lookups mixed into ``CallResolver``: ancestors, MRO and ``super`` calls."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator

from .lang_helpers.python import is_local_definition
from .models import CallSite, HeritageRelation, ParsedFile, Symbol
from .resolved_call import ResolvedCall
from .symbol_identity import outer_scope

# The graph's prefix for an import target outside the repository. Also marks a
# Python base class the repository does not declare, in an MRO walk.
_EXTERNAL_PREFIX = "external:"


# Ancestors within four hops: ``heritage_ancestors`` bounds expansion, not
# reach, so 3 reaches 4.
_MAX_ANCESTOR_EXPAND_DEPTH = 3

# ``if TYPE_CHECKING:`` or ``elif typing.TYPE_CHECKING:``, the block a stub sits in.
_TYPE_CHECKING_IF = re.compile(r"\s*(?:el)?if\s+(?:\w+\.)*TYPE_CHECKING\s*:")


# A ``class`` or ``def`` header: where a walk out of nested blocks stops.
_SCOPE_HEADER = re.compile(r"\s*(?:async\s+)?(?:def|class)\s")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _is_super_call(call: CallSite, language: str) -> bool:
    """Python's ``super().m()`` (a chained call), or Java's, Apex's and Kotlin's ``super.m()``.

    Pascal's ``inherited m`` arrives with ``super`` as its receiver
    (languages/pascal_names.py).
    """
    if language in ("java", "apex", "kotlin", "pascal"):
        return call.receiver_name == "super"
    receiver = call.receiver_call
    return (
        language == "python"
        and receiver is not None
        and receiver.target_name == "super"
        and receiver.receiver_name is None
    )


def _c3_merge(sequences: list[tuple[str, ...]]) -> list[str] | None:
    """The C3 merge step of Python's MRO; None when no consistent order exists."""
    pending = [list(seq) for seq in sequences if seq]
    merged: list[str] = []
    while pending:
        head = next(
            (seq[0] for seq in pending if not any(seq[0] in other[1:] for other in pending)),
            None,
        )
        if head is None:
            return None
        merged.append(head)
        pending = [rest for seq in pending if (rest := seq[1:] if seq[0] == head else seq)]
    return merged


def _is_class(symbol: Symbol | None) -> bool:
    """A class, or a C++ ``struct``, which differs from one only in default access."""
    kind = getattr(symbol, "kind", None)
    return kind == "class" or (kind == "struct" and symbol.language == "cpp")


def _relations_of(symbol: Symbol, parsed: ParsedFile) -> list[HeritageRelation]:
    """The bases *parsed* records for *symbol*, and not for a namesake local to a function."""
    relations = [r for r in parsed.heritage if r.child_name == symbol.name]

    def outside(of: Symbol, relation: HeritageRelation) -> bool:
        return not of.start_line <= relation.line <= of.end_line

    if is_local_definition(symbol):
        return [r for r in relations if not outside(symbol, r)]
    if all(not outside(symbol, r) for r in relations):
        return relations
    local = [s for s in parsed.symbols if s.name == symbol.name and is_local_definition(s)]
    return [r for r in relations if all(outside(s, r) for s in local)]


def _extract_class_id(symbol_id: str) -> str | None:
    """``path::Cls::meth`` -> ``path::Cls``; None when no class encloses it.

    The heritage graph is keyed on the class's own symbol id, so the class
    *name* alone cannot be looked up in it — that is the name-keyed shortcut
    the walk exists to avoid.
    """
    parts = symbol_id.split("::")
    return "::".join(parts[:-1]) if len(parts) >= 3 else None


class InheritanceMixin:
    """Ancestor, superclass-chain and MRO lookups over the resolved heritage."""

    def _super_call(self, call: CallSite, caller_id: str) -> ResolvedCall | None:
        """``super().m()``: the first class after the caller's own in its MRO to declare ``m``.

        Java's and Kotlin's ``super.m()`` arrive here too, with ``super`` as
        their receiver.

        Never handed to the bare-name tiers, which answered with whichever
        same-named method the file declared last. A base outside the
        repository ends the walk unresolved: it may declare ``m`` itself.

        Ceiling: ``super(C, self)`` is read as the caller's own class, since
        the call site keeps no argument text. A ``C`` naming another class
        starts the walk in the wrong place; reading the first argument would
        close it.
        """
        class_id = _extract_class_id(caller_id)
        skip = 1
        if call.scope_name:
            class_id, skip = self._qualified_super(caller_id, call.scope_name)
        mro = self._mro(class_id) if class_id is not None else None
        for ancestor in (mro or ())[skip:]:
            if ancestor.startswith(_EXTERNAL_PREFIX):
                return None
            sym_id = self._declares(ancestor, call.target_name)
            if sym_id is not None:
                return ResolvedCall(caller_id, sym_id, 0.90, call.line, "self_inherited")
        return None

    def _qualified_super(self, caller_id: str, qualifier: str) -> tuple[str | None, int]:
        """Where ``S.super.m()`` (Java) or ``super<S>.m()`` (Kotlin) starts its walk.

        Also how many classes it skips. Java's ``S`` names an enclosing class,
        whose superclass is meant, or a direct superinterface of the caller's
        class, whose own ``m`` is. Kotlin's ``S`` is always a direct supertype.
        """
        def named(type_id: str) -> bool:
            return getattr(self._symbols_by_id.get(type_id), "name", None) == qualifier

        class_id = self._caller_class_id(caller_id)
        kotlin = getattr(self._symbols_by_id.get(caller_id), "language", None) == "kotlin"
        node = "" if kotlin else class_id
        while "::" in node:
            if named(node):
                return node, 1
            node = outer_scope(node)
        interfaces = [p for p in self._heritage_parents.get(class_id, ()) if named(p)]
        return (interfaces[0], 0) if len(interfaces) == 1 else (None, 0)

    def _mro(self, class_id: str, visiting: frozenset[str] = frozenset()) -> tuple[str, ...] | None:
        """Python's C3 linearization of *class_id*, or None when it cannot be built.

        A base outside the repository is kept as an opaque leaf, so the walk
        can tell where in the order it sits without knowing its own bases.
        """
        if class_id in self._mros:
            return self._mros[class_id]
        bases = self._declared_bases(class_id)
        mro: tuple[str, ...] | None = None
        if bases is not None and class_id not in visiting:
            inner = visiting | {class_id}
            chains: list[tuple[str, ...]] = []
            for base in bases:
                external = base.startswith(_EXTERNAL_PREFIX)
                chain = (base,) if external else self._mro(base, inner)
                if chain is None:
                    break
                chains.append(chain)
            else:
                merged = _c3_merge([*chains, tuple(bases)])
                mro = None if merged is None else (class_id, *merged)
        self._mros[class_id] = mro
        return mro

    def _declared_bases(self, class_id: str) -> list[str] | None:
        """*class_id*'s bases in declaration order, each an in-repo class id or an external marker.

        The resolved heritage is an unordered id set, so each declared name is
        matched back to its id through the symbol's name, or the name an import
        alias stands for. None when a name matches two ids, or the file
        declares two classes of this name.
        """
        symbol = self._symbols_by_id.get(class_id)
        file_path = self._symbol_paths_by_id.get(class_id)
        parsed = self._parsed_files.get(file_path) if file_path else None
        if symbol is None or file_path is None or parsed is None:
            return None
        relations = _relations_of(symbol, parsed)
        if len({r.line for r in relations}) > 1:
            return None
        parents = self._heritage_parents.get(class_id, ())
        bindings = self._import_bindings.get(file_path, {})
        bases: list[str] = []
        for relation in relations:
            binding = bindings.get(relation.parent_name)
            names = {relation.parent_name, binding.exported_name if binding else None}
            hits = [
                p for p in parents if (s := self._symbols_by_id.get(p)) is not None and s.name in names
            ]
            if len(hits) > 1:
                return None
            bases.append(hits[0] if hits else _EXTERNAL_PREFIX + relation.parent_name)
        return bases

    def _inherited_method(self, caller_id: str, method_name: str) -> str | None:
        """The method of this name an ancestor of the caller's class declares.

        Ambiguity is terminal: when two ancestors on different branches declare
        the name there is no way to tell which one the call means, and picking
        either mints an edge to a class the call may never reach. Refusing
        costs an edge; guessing costs correctness. Python's MRO does tell, so
        Python asks it first (``_python_inherited_method``).
        """
        if not self._heritage_parents:
            return None
        if _extract_class_id(caller_id) is None:
            return None
        class_id = self._caller_class_id(caller_id)
        # The caller's own class answers even when Strategy 3 declined it for
        # recursion; an ancestor's declaration of the name is not the target.
        if self._declares(class_id, method_name) is not None:
            return None
        return self._ancestor_method(class_id, method_name, caller_id)

    def _python_inherited_method(self, caller_id: str, method_name: str) -> str | None:
        """A Python ``self.m()``'s inherited target: the MRO's answer first.

        Where the walk stops unanswered at a base outside the repository, the
        unique-ancestor tier answers as for other languages, unless its one
        declaration sits under ``if TYPE_CHECKING:`` and so never runs.
        """
        found = self._python_mro_method(caller_id, method_name)
        if found is None:
            found = self._inherited_method(caller_id, method_name)
            if found is not None and self._type_checking_only(found):
                return None
        return found

    def _python_mro_method(self, caller_id: str, method_name: str) -> str | None:
        """The method a Python ``self.m()`` reaches through the caller's class's MRO.

        ``_inherited_method`` declines an override up one chain
        (``Env.get_paths`` and ``SystemEnv.get_paths`` both reach ``NullEnv``)
        and anything past four hops, and can pick a near branch over a far one
        the MRO puts first. The MRO orders all of those, so the first class
        after the caller's own that declares the name is the one that runs.
        A base outside the repository ends the walk unanswered, since it may
        declare the name itself. Ceiling: such a base is an opaque leaf, so its
        own ancestry cannot reorder the classes before it; that takes a library
        class inheriting from a repository one. A def under
        ``if TYPE_CHECKING:`` does not exist at runtime, so the walk passes
        over it.
        """
        if _extract_class_id(caller_id) is None:
            return None
        class_id = self._caller_class_id(caller_id)
        if self._declares(class_id, method_name) is not None:
            return None
        found = self._first_declaring((self._mro(class_id) or ())[1:], method_name)
        return None if found == caller_id else found

    def _first_declaring(self, classes: Iterable[str], method_name: str) -> str | None:
        """The method the first of *classes*, in MRO order, declares at runtime."""
        for class_id in classes:
            if class_id.startswith(_EXTERNAL_PREFIX):
                return None
            sym_id = self._declares(class_id, method_name)
            if sym_id is not None and not self._type_checking_only(sym_id):
                return sym_id
        return None

    def _python_class_method(self, class_id: str, method_name: str) -> str | None:
        """The method a Python class has under *method_name*, its own or an inherited one."""
        if not _is_class(self._symbols_by_id.get(class_id)):
            return None
        return self._first_declaring(self._mro(class_id) or (class_id,), method_name)

    def _type_checking_only(self, sym_id: str) -> bool:
        """Whether a Python def sits inside an ``if TYPE_CHECKING:`` block of its class.

        Walks the enclosing block headers outward and stops at the first
        ``class`` or ``def`` one. Ceiling: the flag is matched by name, so a
        module rebinding ``TYPE_CHECKING = True`` is read as the typing flag.
        """
        found = self._type_checking_defs.get(sym_id)
        if found is None:
            found = self._type_checking_defs[sym_id] = self._reads_type_checking_only(sym_id)
        return found

    def _reads_type_checking_only(self, sym_id: str) -> bool:
        """``_type_checking_only`` read off the def's enclosing lines."""
        symbol = self._symbols_by_id.get(sym_id)
        file_path = self._symbol_paths_by_id.get(sym_id)
        if symbol is None or file_path is None:
            return False
        lines = self._lines_of(file_path)
        if not 0 < symbol.start_line <= len(lines):
            return False
        indent = _indent(lines[symbol.start_line - 1])
        for line in reversed(lines[: symbol.start_line - 1]):
            if not line.strip() or line.lstrip().startswith("#") or _indent(line) >= indent:
                continue
            if _TYPE_CHECKING_IF.match(line):
                return True
            if _SCOPE_HEADER.match(line):
                return False
            indent = _indent(line)
        return False

    def _ancestor_method(
        self, class_id: str, method_name: str, caller_id: str, *, class_chain_first: bool = False
    ) -> str | None:
        """The one method of this name *class_id*'s ancestors declare, never the caller.

        With *class_chain_first*, Java's rule: the nearest declaration up the
        single superclass chain overrides the rest, so it answers before the
        uniqueness check over every ancestor.
        """
        if class_chain_first:
            nearest = self._superclass_chain_method(class_id, method_name)
            if nearest is not None:
                return None if nearest == caller_id else nearest
        hits = set()
        for ancestor in self._ancestors_of(class_id):
            sym_id = self._declares(ancestor, method_name)
            if sym_id is not None and sym_id != caller_id:
                hits.add(sym_id)
        return next(iter(hits)) if len(hits) == 1 else None

    def _superclass_chain_method(self, class_id: str, method_name: str) -> str | None:
        """The nearest declaration of *method_name* up the single superclass chain."""
        for node in self._superclass_chain(class_id):
            sym_id = self._declares(node, method_name)
            if sym_id is not None:
                return sym_id
        return None

    def _superclass_chain(self, class_id: str) -> Iterator[str]:
        """*class_id*'s superclasses, nearest first.

        The walk stops where a type has no class parent, more than one, or
        one already seen. A C++ ``struct`` is a class.
        """
        node, seen = class_id, {class_id}
        while True:
            parents = [
                p
                for p in self._followed_parents(node)
                if _is_class(self._symbols_by_id.get(p))
            ]
            if len(parents) != 1 or parents[0] in seen:
                return
            seen.add(parents[0])
            node = parents[0]
            yield node

    def _declares(self, class_id: str, method_name: str) -> str | None:
        """The symbol a type node declares under *method_name*, or None.

        Splitting on the *first* separator, not the last: a nested class is
        ``path::Outer::Inner`` and ``_file_methods`` keys it under ``Inner``
        in ``path``. A missed lookup would hide an ancestor from
        ``_ancestor_method``'s ambiguity check and let a wrong single candidate through.
        """
        symbol = self._symbols_by_id.get(class_id)
        if symbol is not None and is_local_definition(symbol):
            return self._python_nested.get((class_id, method_name))
        file_path, _, name = class_id.partition("::")
        return self._file_methods.get(file_path, {}).get((name.rpartition("::")[2], method_name))

    def _followed_parents(self, type_id: str) -> list[str]:
        """*type_id*'s resolved parents a walk follows, sorted."""
        parents = self._heritage_parents.get(type_id, set())
        if getattr(self._symbols_by_id.get(type_id), "language", None) == "cpp":
            return self._cpp_followed_parents(type_id, parents)
        return sorted(parents)

    def _ancestors_of(self, class_id: str) -> tuple[str, ...]:
        got = self._ancestors.get(class_id)
        if got is None:
            from .heritage_resolver import heritage_ancestors

            # Sorted: the walk expands an anchor only on its first visit, so
            # branch order decides the result and must be stable.
            reached = heritage_ancestors(
                class_id,
                self._followed_parents,
                max_expand_depth=_MAX_ANCESTOR_EXPAND_DEPTH,
            )
            reached.discard(class_id)
            got = tuple(sorted(reached))
            self._ancestors[class_id] = got
        return got
