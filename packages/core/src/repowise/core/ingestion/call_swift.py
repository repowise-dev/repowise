"""Swift calls mixed into ``CallResolver``: overloads by argument label, local functions."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

from .call_receiver_typing import _FUNCTION_KINDS, _TYPE_KINDS
from .lang_helpers import swift
from .lang_helpers.python import is_local_definition
from .models import CallSite, Symbol
from .resolved_call import ResolvedCall

#: Receivers that name the type around the caller.
_OWN_RECEIVERS = frozenset({None, "self", "Self"})


class SwiftCallsMixin:
    """A Swift call names its function's labels, so they alone settle most overload sets."""

    def _swift_call(self, file_path: str, call: CallSite) -> ResolvedCall | None:
        """What a Swift call runs: a function local to the caller, a member of the caller's
        own type, whose members may stand in any file, else what the shared tiers answer."""
        self._swift_tied = ()
        if call.receiver_name in _OWN_RECEIVERS and not (
            call.receiver_call or call.on_unnamed_object
        ):
            own = self._swift_own_call(file_path, call, call.caller_symbol_id or "")
            if own is not None or self._swift_tied:
                return own
        found = self._resolve_one(file_path, call)
        if found is not None and call.on_unnamed_object and not self._swift_is_implicit(found):
            return None
        return found

    def _swift_own_call(
        self, file_path: str, call: CallSite, caller_id: str
    ) -> ResolvedCall | None:
        if call.receiver_name is None:
            local = self._swift_local_function(file_path, call, caller_id)
            if local is not None:
                return ResolvedCall(caller_id, local, 0.95, call.line, "same_file")
        found = self._swift_own_members(file_path, call, caller_id)
        target = self._swift_pick(found) if found else None
        if target is None:
            return None
        return ResolvedCall(caller_id, target, 0.95, call.line, "enclosing_class")

    def _swift_is_implicit(self, found: ResolvedCall) -> bool:
        """Whether ``.f(x)`` can name it: a static member or a case of an ``enum``."""
        callee = self._symbols_by_id.get(found.callee_id)
        if callee is None or callee.parent_name is None:
            return callee is None
        return callee.kind not in _FUNCTION_KINDS or "static" in callee.modifiers

    def _swift_own_members(self, file_path: str, call: CallSite, caller_id: str) -> list[str]:
        if call.receiver_name is None and self._shadowed_by_local(file_path, call, caller_id):
            return []
        owner = self._swift_type_around(file_path, caller_id)
        if owner is None:
            return []
        return self._swift_takers(file_path, owner, call) or self._swift_takers(
            file_path, owner.rpartition(".")[2], call
        )

    def _swift_overload(self, resolved: ResolvedCall, call: CallSite) -> ResolvedCall | None:
        """*resolved* on the one member of its name whose labels the call writes.

        None when no member has them, and when several do: those differ in types alone.
        """
        callee = self._symbols_by_id.get(resolved.callee_id)
        if callee is None or call.argument_labels is None or is_local_definition(callee):
            return resolved
        if callee.kind not in _FUNCTION_KINDS:
            # A property holds a closure of another place: the call runs that, not the property.
            return resolved if self._swift_type_in_scope(callee, resolved, call) else None
        path = self._symbol_paths_by_id[callee.id]
        found = self._swift_takers(path, callee.parent_name, call)
        target = self._swift_pick(found)
        return None if target is None else replace(resolved, callee_id=target)

    def _swift_type_in_scope(self, callee: Symbol, resolved: ResolvedCall, call: CallSite) -> bool:
        """Whether the caller sees the type *callee* by the name the call writes. Without
        the type around it, one inside another is seen only there and in what derives from it."""
        if callee.kind not in _TYPE_KINDS:
            return False
        if not callee.parent_name or call.receiver_name or call.receiver_call:
            return True
        path = self._symbol_paths_by_id.get(resolved.caller_id, "")
        around = self._swift_type_around(path, resolved.caller_id) if path else None
        return callee.parent_name.rpartition(".")[2] in self._swift_scopes(around)

    def _swift_scopes(self, owner: str | None) -> frozenset[str]:
        """The names of the type *owner*, the types around it and those they derive from."""
        pending = set((owner or "").split("."))
        seen: set[str] = set()
        while pending:
            name = pending.pop()
            seen.add(name)
            for symbol in self._swift_declared_types().get(name, ()):
                around = {
                    s.name
                    for p in self._heritage_parents.get(symbol.id, ())
                    if (s := self._symbols_by_id.get(p))
                }
                pending |= (around | set((symbol.parent_name or "").split("."))) - seen
        return frozenset(seen - {""})

    def _swift_declared_types(self) -> dict[str, list[Symbol]]:
        """Every Swift type by its name, extensions left out."""
        if self._swift_types is None:
            self._swift_types = defaultdict(list)
            for symbol in self._symbols_by_id.values():
                if symbol.language == "swift" and symbol.kind in _TYPE_KINDS - {"impl"}:
                    self._swift_types[symbol.name].append(symbol)
        return self._swift_types

    def _swift_pick(self, found: list[str]) -> str | None:
        """The one of *found* the call means, None when types or constraints would decide.

        A protocol's requirement stands for its default implementations.
        """
        if len(found) > 1:
            found = [m for m in found if self._swift_is_requirement(m)] or found
        if len(found) == 1:
            return found[0]
        self._swift_tied = tuple(found)
        return None

    def _swift_is_requirement(self, member: str) -> bool:
        symbol = self._symbols_by_id[member]
        path = self._symbol_paths_by_id[member]
        return any(
            s.kind == "interface"
            and self._symbol_paths_by_id[s.id] == path
            and s.start_line <= symbol.start_line <= s.end_line
            for s in self._swift_declared_types().get(symbol.parent_name or "", ())
        )

    def _swift_members(self, index_id: str) -> list[str]:
        """The members of the overload set *index_id* is in, or itself alone."""
        rep = self._overload_rep.get(index_id, index_id)
        return [m for m, _ in self._overload_members.get(rep, ())] or [index_id]

    def _swift_admits(self, member: str, call: CallSite) -> bool:
        symbol = self._symbols_by_id[member]
        declared = swift.parameters(symbol.signature or "")
        return declared is None or swift.admits(declared, swift.Labels(*call.argument_labels))

    def _swift_takers(self, file_path: str, owner: str | None, call: CallSite) -> list[str]:
        """The functions called as the call writes that take its labels: members of *owner*,
        or those outside any type.

        A type has its members in any file. Where several types are called *owner*, the
        one *file_path* declares is meant.
        """
        if call.argument_labels is None:
            return []
        key = (file_path, owner, call.target_name, call.argument_labels)
        found = self._swift_taking.get(key)
        if found is None:
            found = self._swift_taking[key] = self._swift_read_takers(file_path, owner, call)
        return found

    def _swift_read_takers(self, file_path: str, owner: str | None, call: CallSite) -> list[str]:
        own: list[str] = []
        elsewhere: list[str] = []
        for path, member in self._swift_namesakes(owner, call.target_name):
            if not self._swift_admits(member, call):
                continue
            if path == file_path:
                own.append(member)
            elif self._symbols_by_id[member].visibility != "private" and self._in_reach_of_build(
                file_path, path
            ):
                elsewhere.append(member)
        declared = [
            self._symbol_paths_by_id[t.id]
            for t in self._swift_declared_types().get(owner or "", ())
        ]
        if own and len(declared) > 1 and file_path in declared:
            return own
        # One module declares a function once, so its copy is another module's.
        written = {self._symbols_by_id[m].signature for m in own} if owner is None else ()
        return own + [m for m in elsewhere if self._symbols_by_id[m].signature not in written]

    def _swift_namesakes(self, owner: str | None, name: str) -> tuple[tuple[str, str], ...]:
        """``(file, id)`` of each function *name* of *owner*, every overload once."""
        key = (owner, name)
        found = self._swift_by_name.get(key)
        if found is None:
            indexed = (
                self._global_methods.get((owner, name), ())
                if owner is not None
                else [(self._symbol_paths_by_id[i], i) for i in self._global_symbols.get(name, ())]
            )
            members = dict.fromkeys(
                (path, member)
                for path, index_id in indexed
                for member in self._swift_members(index_id)
            )
            found = self._swift_by_name[key] = tuple(
                (path, member)
                for path, member in members
                if (symbol := self._symbols_by_id[member]).language == "swift"
                and symbol.kind in _FUNCTION_KINDS
                and symbol.parent_name == owner
            )
        return found

    def _swift_type_around(self, file_path: str, caller_id: str) -> str | None:
        """The name of the type whose body, or extension's, holds the caller."""
        caller = self._symbols_by_id.get(caller_id)
        while caller is not None and is_local_definition(caller):
            caller = self._swift_locals_of(file_path)[1].get(caller.id)
        if caller is None:
            return None
        return caller.name if caller.kind in _TYPE_KINDS else caller.parent_name

    def _swift_local_function(self, file_path: str, call: CallSite, caller_id: str) -> str | None:
        """The function of the call's name declared in a body around the caller, nearest first.

        Two of one body stand in blocks of their own: the last one above the call is meant.
        """
        functions, hosts = self._swift_locals_of(file_path)
        candidates = functions.get(call.target_name)
        if not candidates:
            return None
        # An initializer is no symbol, so its functions have the type as their host.
        bodies = {caller_id}
        while (around := hosts.get(caller_id)) is not None and around.id not in bodies:
            caller_id = around.id
            bodies.add(caller_id)
        seen = [
            f
            for f in candidates
            if (host := hosts.get(f.id)) is not None
            and host.id in bodies
            and host.start_line <= call.line <= host.end_line
            and (call.argument_labels is None or self._swift_admits(f.id, call))
        ]
        if not seen:
            return None
        inner = max(hosts[f.id].start_line for f in seen)
        seen = [f for f in seen if hosts[f.id].start_line == inner]
        above = [f for f in seen if f.start_line <= call.line]
        return above[-1].id if above else seen[0].id

    def _swift_locals_of(self, file_path: str) -> tuple[dict[str, list[Symbol]], dict[str, Symbol]]:
        """``({name: its local functions}, {local function id: the symbol whose body holds it})``."""
        found = self._swift_locals.get(file_path)
        if found is None:
            symbols = self._parsed_files[file_path].symbols
            functions: dict[str, list[Symbol]] = {}
            hosts: dict[str, Symbol] = {}
            for symbol in symbols:
                if not is_local_definition(symbol):
                    continue
                functions.setdefault(symbol.name, []).append(symbol)
                around = [
                    s
                    for s in symbols
                    if s is not symbol
                    and s.start_line <= symbol.start_line
                    and symbol.end_line <= s.end_line
                    # On the same lines only the id tells which one holds the other.
                    and (
                        not is_local_definition(s)
                        or (s.start_line, s.end_line) != (symbol.start_line, symbol.end_line)
                        or symbol.id.startswith(f"{s.id}::")
                    )
                ]
                if around:
                    hosts[symbol.id] = min(
                        around,
                        key=lambda s, symbol=symbol: (
                            s.end_line - s.start_line,
                            not symbol.id.startswith(f"{s.id}::"),
                            -len(s.id),
                        ),
                    )
            found = self._swift_locals[file_path] = (functions, hosts)
        return found


__all__ = ["SwiftCallsMixin"]
