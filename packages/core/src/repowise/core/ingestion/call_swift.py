"""Swift calls mixed into ``CallResolver``: overloads by argument label, local functions."""

from __future__ import annotations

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
        if call.receiver_name in _OWN_RECEIVERS and not (
            call.receiver_call or call.on_unnamed_object
        ):
            caller_id = call.caller_symbol_id or ""
            local = self._swift_local_function(file_path, call, caller_id)
            if local is not None:
                return ResolvedCall(caller_id, local, 0.95, call.line, "same_file")
            found = self._swift_own_members(file_path, call, caller_id)
            if found:
                target = self._swift_pick(found, caller_id)
                if target is None:
                    return None
                return ResolvedCall(caller_id, target, 0.95, call.line, "enclosing_class")
        found_by_name = self._resolve_one(file_path, call)
        if found_by_name is not None and call.on_unnamed_object:
            callee = self._symbols_by_id.get(found_by_name.callee_id)
            if callee is not None and callee.parent_name is None:
                return None  # ``.f(x)`` names a member, never a free function
        return found_by_name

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
        if callee is None or call.argument_labels is None:
            return resolved
        if callee.kind not in _FUNCTION_KINDS:
            # A property holds a closure of another place: the call runs that, not the property.
            return resolved if callee.kind in _TYPE_KINDS else None
        found = [m for m in self._swift_members(callee.id) if self._swift_admits(m, call)]
        if not found and callee.parent_name:
            path = self._symbol_paths_by_id[callee.id]
            found = self._swift_takers(path, callee.parent_name, call)
        target = self._swift_pick(found, resolved.caller_id)
        return None if target is None else replace(resolved, callee_id=target)

    def _swift_pick(self, found: list[str], caller_id: str) -> str | None:
        """The one of *found* a call from *caller_id* means, None when types would decide.

        A protocol's requirement stands for its default implementations, and a function
        beside one namesake hands on to it far more often than it calls itself.
        """
        if len(found) > 1:
            found = [m for m in found if self._swift_is_requirement(m)] or found
        if len(found) > 1:
            found = [m for m in found if m != caller_id]
        if len({(self._symbol_paths_by_id[m], self._swift_written(m)) for m in found}) == 1:
            return found[-1]  # the arms of an ``#if``: the last one asks for nothing special
        return None

    def _swift_written(self, member: str) -> tuple[str | None, str | None]:
        symbol = self._symbols_by_id[member]
        return symbol.parent_name, symbol.signature

    def _swift_is_requirement(self, member: str) -> bool:
        symbol = self._symbols_by_id[member]
        return any(
            s.kind == "interface"
            and s.name == symbol.parent_name
            and s.start_line <= symbol.start_line <= s.end_line
            for s in self._parsed_files[self._symbol_paths_by_id[member]].symbols
        )

    def _swift_members(self, index_id: str) -> list[str]:
        """The members of the overload set *index_id* is in, or itself alone."""
        rep = self._overload_rep.get(index_id, index_id)
        return [m for m, _ in self._overload_members.get(rep, ())] or [index_id]

    def _swift_admits(self, member: str, call: CallSite) -> bool:
        symbol = self._symbols_by_id[member]
        declared = swift.parameters(symbol.signature or "")
        return declared is None or swift.admits(declared, swift.Labels(*call.argument_labels))

    def _swift_takers(self, file_path: str, owner: str, call: CallSite) -> list[str]:
        """The members *owner* declares under the call's name that take its labels.

        Those of *file_path* alone when there is any beside the caller: a namesake type of
        another file is a different one.
        """
        if call.argument_labels is None:
            return []
        own: list[str] = []
        elsewhere: list[str] = []
        for path, index_id in self._global_methods.get((owner, call.target_name), ()):
            symbol = self._symbols_by_id[index_id]
            if symbol.language != "swift" or symbol.kind not in _FUNCTION_KINDS:
                continue
            taking = [m for m in self._swift_members(index_id) if self._swift_admits(m, call)]
            if path == file_path:
                own += taking
            elif taking and self._in_reach_of_build(file_path, path):
                elsewhere += taking
        beside = any(m != call.caller_symbol_id for m in own)
        return list(dict.fromkeys(own if beside else own + elsewhere))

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
        seen = [
            f
            for f in candidates
            if (host := hosts.get(f.id)) is not None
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
                ]
                if around:
                    hosts[symbol.id] = min(around, key=lambda s: s.end_line - s.start_line)
            found = self._swift_locals[file_path] = (functions, hosts)
        return found


__all__ = ["SwiftCallsMixin"]
