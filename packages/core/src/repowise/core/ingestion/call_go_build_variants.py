"""Go build variants: one function written once per platform, in separate files.

``newOSMon`` in ``netmon_linux.go``, ``netmon_darwin.go`` and a
``//go:build !linux && !darwin`` fallback are one name to Go, and a build
compiles exactly one of them. A call resolved to any copy therefore stands
for every copy the calling file can be built with: an unconstrained caller
reaches all of them, a caller in ``x_linux.go`` only the copy whose
constraint holds together with ``linux``.

A copy whose constraint cannot be read, or a caller that imports ``"C"``
(cgo) or dot-imports a package, keeps the single edge the tiers chose: a
cgo file builds only with ``cgo`` set, and a dot import can supply the very
name a sibling variant defines, so neither caller proves which copy it means.
"""

from __future__ import annotations

import re
from collections import defaultdict
from functools import cache
from pathlib import PurePosixPath

from .languages.go_build_constraints import ConstraintError, Expr, compatible, file_expr
from .models import CallSite
from .resolved_call import ResolvedCall
from .symbol_identity import SYMBOL_SEP, file_of_symbol

_VARIANT_KINDS = frozenset(("function", "method"))


@cache
def _binds(name: str) -> re.Pattern[str]:
    """``name :=``, ``a, name :=``, ``var name``, ``name func(`` / ``name T`` as a parameter."""
    n = re.escape(name)
    return re.compile(
        rf"(?<![\w.])(?:\w+[ \t]*,[ \t]*)*{n}[ \t]*(?:,[ \t]*\w+[ \t]*)*:="
        rf"|\bvar[ \t]+(?:\w+[ \t]*,[ \t]*)*{n}\b"
        rf"|\bvar[ \t]*\([ \t]*{n}\b"
        rf"|[(,]\s*{n}[ \t]+[\w*\[(.]"
        # ``(F, G T)``: a parameter group, never the argument list ``g(F, x)``.
        rf"|[(,]\s*{n}[ \t]*,(?:[ \t]*\w+[ \t]*,)*[ \t]*\w+[ \t]+[\w*\[(.]"
        # A line of a grouped ``var (...)``: ``F = ...``, ``F T = ...``.
        rf"|(?m:^[ \t]*{n}(?:[ \t]*,[ \t]*\w+)*(?:[ \t]+[\w.*\[\]() ]+?)?[ \t]*=(?!=))"
    )


# ``import `C``` written as a raw string, which the import list may not carry.
_RAW_CGO_IMPORT = re.compile(rb"(?m)^[ \t]*(?:import[ \t]*)?\(?[ \t]*(?:/\*.*?\*/[ \t]*)?`C`")


class GoBuildVariantsMixin:
    """Fan a Go call out to the build variants its caller can be built with."""

    _go_variant_groups: dict[str, tuple[str, ...]] | None = None
    _go_file_exprs: dict[str, Expr | None]

    def _go_variant_group(self, sym_id: str) -> tuple[str, ...] | None:
        """Every copy of *sym_id* in its package's other files, itself included; None if alone."""
        if self._go_variant_groups is None:
            self._go_variant_groups = self._index_go_variants()
        return self._go_variant_groups.get(sym_id)

    def _index_go_variants(self) -> dict[str, tuple[str, ...]]:
        """Group same-named functions and methods per (package dir, package clause)."""
        self._go_file_exprs = {}
        index = self._get_go_index()  # type: ignore[attr-defined]
        if index is None:
            return {}
        parsed_files = self._parsed_files  # type: ignore[attr-defined]
        groups: dict[str, tuple[str, ...]] = {}
        for pkg in index.packages.values():
            if len(pkg.files) < 2:
                continue
            by_key: dict[tuple[str, str], list[str]] = defaultdict(list)
            for path in pkg.files:
                parsed = parsed_files.get(path)
                if parsed is None:
                    continue
                clause = pkg.file_heads.get(path, ("", ()))[0]
                if not clause:
                    continue  # an unread clause cannot tell a test package apart
                for sym in parsed.symbols:
                    if sym.kind in _VARIANT_KINDS:
                        by_key[(clause, sym.id.partition(SYMBOL_SEP)[2])].append(sym.id)
            for ids in by_key.values():
                if len({file_of_symbol(i) for i in ids}) < 2:
                    continue
                group = tuple(ids)
                for sym_id in group:
                    groups[sym_id] = group
        return groups

    def _go_constraint(self, path: str, *, caller: bool) -> Expr | None:
        """*path*'s build constraint, or None when it cannot be read with certainty."""
        key = f"{'caller' if caller else 'callee'}:{path}"
        if key in self._go_file_exprs:
            return self._go_file_exprs[key]
        expr: Expr | None = None
        index = self._get_go_index()  # type: ignore[attr-defined]
        pkg = index.package_for_file(path) if index is not None else None
        parsed = self._parsed_files.get(path)  # type: ignore[attr-defined]
        if pkg is not None and parsed is not None and path in pkg.file_heads:
            cgo = any(imp.module_path == "C" for imp in parsed.imports) or bool(
                _RAW_CGO_IMPORT.search(self._raw_source(path))  # type: ignore[attr-defined]
            )
            dot = any("*" in imp.imported_names for imp in parsed.imports)
            if not (caller and (cgo or dot)):
                try:
                    expr = file_expr(path, pkg.file_heads[path][1])
                except ConstraintError:
                    expr = None
                if expr is not None and cgo:
                    expr = ("&&", expr, "cgo")
        self._go_file_exprs[key] = expr
        return expr

    def _go_buildable_variants(
        self, caller_file: str, group: tuple[str, ...]
    ) -> tuple[str, ...] | None:
        """The copies in *group* a file in *caller_file* can be built with.

        None when any constraint cannot be read or decided, or when no copy
        fits: the caller then keeps the one copy the tiers chose.
        """
        if not caller_file.endswith(".go") or PurePosixPath(caller_file).name.startswith(
            ("_", ".")
        ):
            return None
        caller_expr = self._go_constraint(caller_file, caller=True)
        if caller_expr is None:
            return None
        kept: list[str] = []
        caller_dir = PurePosixPath(caller_file).parent
        for sym_id in group:
            path = file_of_symbol(sym_id)
            # Test files build only into their own package's tests, and go
            # build skips a file whose name starts with ``_`` or ``.``.
            if path.endswith("_test.go") and not (
                caller_file.endswith("_test.go") and PurePosixPath(path).parent == caller_dir
            ):
                continue
            if PurePosixPath(path).name.startswith(("_", ".")):
                continue
            expr = self._go_constraint(path, caller=False)
            if expr is None:
                return None
            fits = compatible(caller_expr, expr)
            if fits is None:
                return None
            if fits:
                kept.append(sym_id)
        return tuple(kept) or None

    def _go_build_variants(
        self, resolved: ResolvedCall, call: CallSite | None = None
    ) -> tuple[str, ...] | None:
        """The Go copies *resolved* fans out to, or None when it is not a Go variant call."""
        if not resolved.callee_id.partition(SYMBOL_SEP)[0].endswith(".go"):
            return None
        group = self._go_variant_group(resolved.callee_id)
        if group is None or self._go_caller_binds(resolved, call):
            return None
        return self._go_buildable_variants(file_of_symbol(resolved.caller_id), group)

    def _go_caller_binds(self, resolved: ResolvedCall, call: CallSite | None) -> bool:
        """Does the caller bind the callee's name, or its package qualifier, itself?

        Then a bare call may run that binding, not the package function, and
        ``p.F()`` may call a field of a local ``p``, not package ``p``.
        Deliberately a text check over the caller's lines: it can only keep
        the single edge, never add one.
        """
        callee = self._symbols_by_id.get(resolved.callee_id)  # type: ignore[attr-defined]
        caller = self._symbols_by_id.get(resolved.caller_id)  # type: ignore[attr-defined]
        if callee is None or caller is None:
            return False
        if callee.kind != "function":
            # A method found by its bare name (a chain hop the receiver did not
            # type) is a guess at one copy; it proves no other.
            return resolved.origin == "same_package"
        raw = self._raw_source(file_of_symbol(resolved.caller_id))  # type: ignore[attr-defined]
        lines = raw.decode("utf-8", "replace").splitlines()
        body = "\n".join(lines[caller.start_line - 1 : caller.end_line])
        names = [callee.name]
        if call is not None and call.receiver_name:
            names.append(call.receiver_name)
        return any(_binds(name).search(body) for name in names)

    def _go_variant_choice(self, caller_file: str, candidates: set[str]) -> str | None:
        """One copy standing for *candidates* when they are all variants of one name.

        A repository-wide lookup sees each copy as a rival; when every
        candidate is a copy of one Go function, the call means that function
        and :meth:`_go_build_variants` fans it out to the copies that fit.
        """
        first = next(iter(candidates))
        if not first.partition(SYMBOL_SEP)[0].endswith(".go"):
            return None
        group = self._go_variant_group(first)
        if group is None or not candidates <= set(group):
            return None
        fitting = self._go_buildable_variants(caller_file, group)
        return fitting[0] if fitting else None
