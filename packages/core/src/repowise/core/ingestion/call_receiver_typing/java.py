"""Java type visibility for typed receivers: member types, access and type parameters.

Ceilings, each a missing type unless it says wrong:

- A member type of a member type (``Outer.Mid.Leaf``), also by ``import q.Outer.Mid.*;``, and
  one of two member types of one simple name in a file, seen from a method of a nested class.
- A member record whose declaration follows a ``{`` (an annotation that holds ``{``, or its
  class's body on its line) is not static for ``import static p.Outer.*;``.
- A builder class written by hand inside a class with Lombok's ``@Builder``: the file then
  declares two types of the name.
- A type that only a one-segment wildcard import (``import m.*;``) brings in.
- A name that only a wildcard import brings in, other than a top-level type's supertype, in a file
  where a type, or a repo parent of one, extends a type outside the repository: a member type of
  that outside type may be the name.
- A top-level type's supertype named like a member type that a type of its file declares.
- A name that wildcard imports of two packages bring in, where one declares it package-private
  and the file cannot use it.
- Wrong: a name that ``import q.Outer.Mid.*;``, or a wildcard import of a class two files
  declare, brings in is read as one of the one wildcard import of a package outside the repository.
- Wrong: a name that a one-segment wildcard import (``import m.*;``) may bring in, beside one other
  wildcard import, is read as the other's.
- Wrong: a ``protected`` member type counts as accessible from a file of another package.
- Wrong: ``Holder.Item`` in a file that imports ``p.Holder`` by a single, wildcard or static
  wildcard import of its class while its own package holds a ``Holder``.
- Wrong: a type parameter declared after an annotation that holds ``{`` or a nested ``(`` reads
  as a type, also where a call gives it a type argument.
- An inherited method, on ``new Foo()`` or ``((Foo) x)``, where the repository has another ``Foo``
  and neither is a member type of an enclosing class, where ``Foo`` is in another file and in no
  package, or where an interface overrides it from its parent interface; a chain on it too.
- A chain on a cast to a type parameter (``((T) x).a().b()``).
- Wrong: ``new Foo()``, ``((Foo) x)`` or ``Foo.m()`` where ``Foo`` is a type outside the
  repository, a type parameter, a class local to the method, or a variable or field, and
  ``o.new Foo()`` beside a top-level ``Foo``, read as the repository's other ``Foo``.
- Wrong: ``new Foo() { ... }.m()`` is read as the ``m`` of ``Foo`` where the body overrides it.
- Wrong: a method counts as inherited by its name alone: a private one, a package-private one of
  another package, a static one of an interface, and one of an interface that ``Object``, an enum
  or a superclass outside the repository also declares.
- Wrong: a chain on a field path, ``super``, a constant, an array element, a literal, a type
  written qualified or an object in parentheses that is no cast, whose inner call is linked by
  its name alone (``BigDecimal.ONE.multiply(b).divide(c)``), is typed by that method's return type.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from ..external_calls import BoundType
from ..language_data import get_builtin_parents
from ..models import CallSite, Symbol
from ..resolvers.java import JavaImports, _is_static, bind_java_type_name, java_imports
from ..resolvers.jvm_workspace import JvmWorkspaceIndex
from ..return_types import declared_return_type
from ..symbol_identity import file_of_symbol, make_symbol_id, outer_scope
from ..type_names import bare_type_name, dotted_type_segments, strip_type_arguments, type_qualifier
from ._shared import _FUNCTION_KINDS, _TYPE_KINDS

# Where a JVM declaration header opens its type-parameter list: after a type's
# name, after a Java method's modifiers and annotations, before its return
# type, or after Kotlin's ``fun`` keyword.
_JAVA_TYPE_PARAMETERS = re.compile(
    r"\b(?:class|interface|record)\s+\w+\s*<"
    r"|\bfun\s*<"
    r"|^(?:\s*(?:@[\w.]+(?:\([^)]*\))?|public|protected|private|static|final|abstract"
    r"|synchronized|native|default|strictfp)\b)*\s*<"
)


#: Methods every class inherits: a static import of the name never wins over them.
_OBJECT_METHODS = frozenset({"clone", "equals", "finalize", "getClass", "hashCode", "notify", "notifyAll", "toString", "wait"})

# Kotlin words that can precede a type parameter's name: variance and ``reified``.
_TYPE_PARAMETER_MODIFIERS = frozenset({"in", "out", "reified"})


def _header_type_parameters(header: str) -> set[str]:
    """The names a Java or Kotlin declaration header's ``<...>`` list declares."""
    opened = _JAVA_TYPE_PARAMETERS.search(header)
    if opened is None:
        return set()
    depth, close = 1, opened.end()
    while close < len(header) and depth:
        depth += {"<": 1, ">": -1}.get(header[close], 0)
        close += 1
    names: set[str] = set()
    for param in strip_type_arguments(header[opened.end() : close - 1]).split(","):
        words = [
            word
            for word in param.split()
            if word not in _TYPE_PARAMETER_MODIFIERS and not word.startswith("@")
        ]
        names.update(words[:1])
    return names


def _self_bounded(header: str, parameter: str, owner: str) -> bool:
    """Is *parameter* declared in *header* as ``parameter extends owner<...>``?"""
    bound = rf"[<,]\s*{re.escape(parameter)}\s+extends\s+{re.escape(owner)}\s*<"
    return re.search(bound, header) is not None


class JavaTypeVisibility:
    """Which type a Java spelling names from a given scope."""

    def _inherited_typed_target(
        self, file_path: str, call: CallSite, caller_id: str, bare: str
    ) -> tuple[str, str] | None:
        """The one ancestor method a typed receiver reaches when its type lacks it.

        The type is the repository's only declaration of *bare*, the repo-wide
        tier's evidence, so the answer is scoped ``global``, and only when the
        caller can see it and no type parameter or import shadows it. A type
        that declares the method itself was refused above for a reason this
        keeps.
        """
        if bare in self._externally_bound_names(file_path):
            return None
        declared = self._kotlin_platform_declaration(file_path, self._declared_types_named(bare))
        if len(declared) != 1 or bare in self._java_type_parameters(file_path, caller_id):
            return None
        type_file, (type_id, *_), _ = declared[0]
        if not self._visible_java_type(file_path, bare, type_file):
            return None
        if self._declares(type_id, call.target_name) is not None:
            return None
        hit = self._ancestor_method(type_id, call.target_name, caller_id, class_chain_first=True)
        if hit is not None and self._is_expect(hit):
            hit = self._kotlin_platform_member(file_path, hit)
        return None if hit is None else (hit, "global")

    def _kotlin_platform_declaration(
        self, file_path: str, declared: list[tuple[str, tuple[str, ...], int]]
    ) -> list[tuple[str, tuple[str, ...], int]]:
        """*declared*, narrowed to the one a Kotlin Multiplatform caller compiles against.

        An ``expect`` type and its ``actual`` twins are one type to the compiler,
        so the caller's source set picks among them (see ``_most_visible``).
        Any other set of same-named types is left as it is.
        """
        if len(declared) < 2 or self._language_of(file_path) != "kotlin":
            return declared
        expect = [ident[0] for _, ident, _ in declared if self._is_expect(ident[0])]
        if len(expect) != 1 or not all(
            self._platform_twin(expect[0], ident[0]) for _, ident, _ in declared
        ):
            return declared
        chosen = self._most_visible(file_path, ((path, ident[0]) for path, ident, _ in declared))
        return [entry for entry in declared if entry[1][0] == chosen]

    def _kotlin_platform_member(self, file_path: str, expect_id: str) -> str | None:
        """The twin of the ``expect`` member *expect_id* that *file_path*'s source set sees.

        Twins share the id past the file path; the caller's own platform's
        ``actual`` outranks the ``expect`` (see ``_most_visible``).
        """
        path = file_of_symbol(expect_id)
        scoped = expect_id[len(path) :]
        name = self._symbols_by_id[expect_id].name
        twins = (
            (file_of_symbol(sym_id), sym_id)
            for sym_id in self._global_symbols.get(name, ())
            if sym_id[len(file_of_symbol(sym_id)) :] == scoped
            and self._platform_twin(expect_id, sym_id)
        )
        return self._most_visible(file_path, twins)

    def _platform_twin(self, expect_id: str, sym_id: str) -> bool:
        """Is *sym_id* *expect_id* itself, or an ``actual`` of it in the same package?"""
        if sym_id == expect_id:
            return True
        symbol = self._symbols_by_id[sym_id]
        owner = self._symbols_by_id.get(self._caller_class_id(sym_id)) if symbol.parent_name else None
        if "actual" not in symbol.modifiers and (owner is None or "actual" not in owner.modifiers):
            return False
        index = self._get_jvm_index()
        expect_path = file_of_symbol(expect_id)
        return index is not None and file_of_symbol(sym_id) in index.same_package_files(expect_path)

    def _visible_java_type(
        self, file_path: str, bare: str, type_file: str, *, wildcard: bool = True
    ) -> bool:
        """Whether Java lets *file_path* write *bare* for the type in *type_file*.

        Its own file, its package, a single-type import of that file, or, with *wildcard*,
        a wildcard import of the package of *type_file*. A type of the file, of its package
        or of a single-type import shadows a type of the same name that a wildcard import
        brings in, so a caller that asks for each of several declarations of a name
        (``_visible_top_level_type``) asks with *wildcard* false first and with it true only
        when none is seen. A caller that asks for a name the repository declares once
        (``_inherited_typed_target``) asks with the wildcard at once.
        A wildcard import of another package is not enough: the name may be its.
        """
        if type_file == file_path or self._import_names.get(file_path, {}).get(bare) == type_file:
            return True
        index = self._get_jvm_index()
        package = index.package_for_file(type_file) if index is not None else None
        if not package:
            return False
        if package == index.package_for_file(file_path):
            return True
        parsed = self._parsed_files.get(file_path)
        if not wildcard or parsed is None:
            return False
        return any(imp.module_path == f"{package}.*" for imp in parsed.imports)

    def _same_jvm_package(self, one: str, other: str) -> bool:
        index = self._get_jvm_index() or JvmWorkspaceIndex()  # with no index, no file has a package
        return one == other or other in index.same_package_files(one, (other,))

    def _read_java_type(self, file_path: str, scope_id: str, spelled: str) -> str:
        """*spelled* as Java reads it in *scope_id*: a member type's id, else its bare name.

        A type id passes through, already read where it was written.
        """
        if "::" in spelled:
            return spelled
        return self._java_written_type(file_path, scope_id, spelled) or bare_type_name(spelled)

    def _java_class_named(
        self, file_path: str, scope_id: str, type_name: str
    ) -> tuple[str, str, str] | None:
        """``(file, class id, tier)`` for *type_name* as Java sees it from *scope_id*.

        A member type, a qualified type, an import, a same-file class, a
        same-package sibling, or a unique wildcard-imported class — never a
        type parameter in scope, and never a bare-name fallback when a
        qualifier names no repository type.
        """
        type_id = self._java_written_type(file_path, scope_id, type_name)
        if type_id is not None:
            return self._located(file_path, type_id)
        if type_qualifier(type_name):
            return None
        bare = bare_type_name(type_name)
        if not bare.isidentifier() or bare in self._java_type_parameters(file_path, scope_id):
            return None
        top_level = self._visible_top_level_type(file_path, bare)
        if top_level is None and bare not in self._externally_bound_names(file_path):
            members = self._wildcard_member_types(file_path, bare)
            top_level = next(iter(members)) if len(members) == 1 else None
        if top_level is None or not self._accessible_type(top_level, file_path):
            return None
        return self._located(file_path, top_level)

    def _wildcard_member_types(self, file_path: str, name: str) -> set[str]:
        parsed = self._parsed_files.get(file_path)
        owners = {
            (self._java_written_type(file_path, file_path, imp.module_path[:-2]), _is_static(imp))
            for imp in (parsed.imports if parsed else ())
            if imp.module_path.endswith(".*")
        }
        # JLS 7.5.2, 7.5.4: ``import p.Outer.*;`` brings in the member types Outer declares,
        # ``import static p.Outer.*;`` the static ones it declares or inherits.
        return {
            m
            for owner, static in owners
            if owner
            and (m := self._member_type(owner, name, file_path))
            and (self._static_member_type(m) if static else m == f"{owner}::{name}")
        }

    def _static_member_type(self, type_id: str) -> bool:
        # JLS 8.5.1, 9.5: a member enum, record or interface, and a member of an interface, is
        # static without the word; Lombok writes its builder static.
        symbol = self._symbols_by_id.get(type_id)
        outer = self._symbols_by_id.get(outer_scope(type_id))
        return symbol is not None and (
            "static" in symbol.modifiers
            or symbol.kind in ("interface", "enum")
            or symbol.is_synthesized
            or getattr(outer, "kind", None) == "interface"
            or f"record {symbol.name}" in self._java_type_header(file_of_symbol(type_id), symbol)
        )

    def _java_written_type(self, file_path: str, scope_id: str, spelled: str) -> str | None:
        """The type id a Java spelling names as a member type, written in *scope_id*.

        A member type of an enclosing class, declared or inherited, shadows an
        import or a package type of its name, so a bare name asks the
        enclosing classes first. ``Outer.Inner`` is the ``Inner`` of the
        ``Outer`` *file_path* sees, and ``p.Outer`` the ``Outer`` package ``p``
        declares. None leaves the name to the ordinary lookup.
        """
        qualifier, name = type_qualifier(spelled), bare_type_name(spelled)
        if not qualifier:
            return self._enclosing_member_type(file_path, scope_id, name)
        if bare_type_name(qualifier)[:1].islower():
            return self._package_type(qualifier, name, file_path)
        owner = self._java_written_type(file_path, scope_id, qualifier)
        if owner is None and not type_qualifier(qualifier):
            owner = self._visible_top_level_type(file_path, qualifier)
        return None if owner is None else self._member_type(owner, name, file_path)

    def _package_type(self, package: str, name: str, from_file: str) -> str | None:
        """The top-level type *name* of the Java package *package* that *from_file* may use."""
        index = self._get_jvm_index()
        type_id = index.type_id_in_package(package, name) if index is not None else ""
        return type_id if self._accessible_type(type_id, from_file) else None

    def _enclosing_member_type(self, file_path: str, scope_id: str, name: str) -> str | None:
        """The member type *name* of the innermost class around *scope_id* that has one.

        A type parameter of the scope or a class around it shadows it, so
        that name is left to the ordinary lookup.
        """
        symbol = self._symbols_by_id.get(scope_id)
        is_type = getattr(symbol, "kind", None) in _TYPE_KINDS
        found = self._innermost_member_type(
            scope_id if is_type else self._caller_class_id(scope_id), name, file_path
        )
        # Read only on a hit: the header scan reads the file.
        if found is not None and name in self._java_type_parameters(file_path, scope_id):
            return None
        return found

    def _innermost_member_type(self, class_id: str, name: str, file_path: str) -> str | None:
        """Walk out from *class_id* through its enclosing types to the first with member *name*."""
        node = class_id
        while "::" in node:
            if getattr(self._symbols_by_id.get(node), "kind", None) in _TYPE_KINDS:
                found = self._member_type(node, name, file_path)
                if found is not None:
                    return found
            node = outer_scope(node)
        return None

    def _member_type(self, type_id: str, name: str, from_file: str) -> str | None:
        """The type *name* that *type_id* declares, else the one it inherits.

        The superclass chain answers nearest first; past it, one ancestor
        (an interface) must be the only one declaring the name. An ancestor's
        member type is inherited only where *from_file* may access it.
        """
        own = f"{type_id}::{name}"
        if self._accessible_type(own, from_file):
            return own
        for owner in self._superclass_chain(type_id):
            member = f"{owner}::{name}"
            if self._inherited_member_type(member, from_file):
                return member
        hits = {
            f"{ancestor}::{name}"
            for ancestor in self._ancestors_of(type_id)
            if self._inherited_member_type(f"{ancestor}::{name}", from_file)
        }
        return next(iter(hits)) if len(hits) == 1 else None

    def _inherited_member_type(self, member_id: str, from_file: str) -> bool:
        """Whether *member_id* is a type a subclass written in *from_file* inherits.

        An accessible one that is not private: private members are not inherited.
        """
        symbol = self._symbols_by_id.get(member_id)
        return symbol is not None and symbol.visibility != "private" and (
            self._accessible_type(member_id, from_file)
        )

    def _accessible_type(self, type_id: str, from_file: str) -> bool:
        """Whether Java lets code in *from_file* use the type *type_id*.

        A private type only within its own top-level class (its file), a
        package-private one only within its package.
        """
        symbol = self._symbols_by_id.get(type_id)
        if symbol is None or symbol.kind not in _TYPE_KINDS:
            return False
        type_file = file_of_symbol(type_id)
        if symbol.visibility == "private":
            return type_file == from_file
        if symbol.visibility == "internal":
            return self._same_jvm_package(type_file, from_file)
        return True

    def _visible_top_level_type(self, file_path: str, name: str) -> str | None:
        """The one top-level type *name* that *file_path* sees, by import, file or package.

        A type of the file, of its package or of a single-type import shadows a type of
        the same name that a wildcard import brings in, so the wildcard is asked last.
        """
        cache = getattr(self, "_visible_top_level_cache", None)
        if cache is None:
            cache = self._visible_top_level_cache = {}
        key = (file_path, name)
        if key not in cache:
            cache[key] = self._seen_top_level_type(file_path, name)
        return cache[key]

    def _seen_top_level_type(self, file_path: str, name: str) -> str | None:
        found = self._class_named(file_path, name)
        if found is not None:
            return found[1]
        if name in self._externally_bound_names(file_path):
            return None
        top_level = [
            path
            for path, identity, _ in self._declared_types_named(name)
            if identity[0] == make_symbol_id(path, name)
        ]
        for wildcard in (False, True):
            ids = {
                make_symbol_id(path, name)
                for path in top_level
                if self._visible_java_type(file_path, name, path, wildcard=wildcard)
            }
            if ids:
                return next(iter(ids)) if len(ids) == 1 else None
        return None

    def _java_member_target(
        self, file_path: str, call: CallSite, caller_id: str, type_id: str
    ) -> tuple[str, str] | None:
        """The method *call* names on the member type *type_id*, and its scope."""
        sym_id = self._declares(type_id, call.target_name) or self._ancestor_method(
            type_id, call.target_name, caller_id, class_chain_first=True
        )
        if sym_id is None:
            return None
        type_file = file_of_symbol(type_id)
        if type_file == file_path:
            return sym_id, "same_file"
        if self._same_jvm_package(type_file, file_path):
            return sym_id, "same_package"
        return sym_id, "import"

    def _java_type_parameters(self, file_path: str, caller_id: str) -> frozenset[str]:
        """Type parameters the caller and its enclosing types declare.

        Read off each declaration header, up to its body's ``{``, since no
        parsed symbol keeps its ``<...>`` list. Bounded type variables (e.g.
        ``<T extends Number>``) are captured by identifier name without bound
        verification under the ingestion heuristic.
        """
        cache = getattr(self, "_java_type_params_cache", None)
        if cache is None:
            cache = {}
            self._java_type_params_cache = cache
        key = (file_path, caller_id)
        if key in cache:
            return cache[key]
        spans = self._spans_for(file_path)
        line = spans.get(caller_id, (0, 0))[0]
        lines = self._text_of(file_path).splitlines()
        names: set[str] = set()
        for sym_id, (start, end) in spans.items():
            symbol = self._symbols_by_id.get(sym_id)
            if not (start <= line <= end and symbol is not None):
                continue
            if symbol.kind not in _TYPE_KINDS and symbol.kind not in _FUNCTION_KINDS:
                continue
            header = "\n".join(lines[start - 1 : end]).partition("{")[0]
            names.update(_header_type_parameters(header))
        frozen = frozenset(names)
        cache[key] = frozen
        return frozen

    def _returns_java_self_type(self, callee_id: str) -> bool:
        """Does *callee_id* return its class's self-bounded type parameter?

        ``B`` of ``class Builder<B extends Builder<B>>`` is the receiver's own
        type, a subclass included, which is how a fluent builder hierarchy
        keeps chaining through a method it inherits. Ceiling: a method's own
        ``<B>`` shadowing the class's is not read.
        """
        symbol = self._symbols_by_id.get(callee_id)
        if symbol is None or not symbol.parent_name:
            return False
        returned = declared_return_type(symbol.signature or "") or ""
        path = file_of_symbol(callee_id)
        owner = self._symbols_by_id.get(self._only_type_in(path, symbol.parent_name) or "")
        if owner is None or not returned.isidentifier():
            return False
        return _self_bounded(self._java_type_header(path, owner), returned, symbol.parent_name)

    def _java_type_header(self, file_path: str, symbol: Symbol) -> str:
        """A type's declaration up to its body, or the signature a synthesised one carries."""
        if "<" in (symbol.signature or ""):
            return symbol.signature or ""
        start, end = self._spans_for(file_path).get(symbol.id, (1, 0))
        return "\n".join(self._text_of(file_path).splitlines()[start - 1 : end]).partition("{")[0]

    # -- Types outside the repository (``external_call_sites``) -------------

    def _java_file_bindings(
        self, file_path: str
    ) -> tuple[JavaImports, frozenset[str], dict[tuple[str, str], BoundType | None]]:
        """The file's imports of non-repo code and its answers so far, kept for
        one file at a time: the graph build asks file by file. A name the file
        declares as a type parameter is answered None throughout it. Ceiling: a
        type of that name elsewhere in the file gets no row."""
        held = getattr(self, "_java_imports_held", None)
        if held is None or held[0] != file_path:
            parsed = self._parsed_files.get(file_path)
            mentions = parsed.type_mentions if parsed else ()
            params = frozenset(m.name for m in mentions if m.kind == "parameter")
            # A ``javax.`` import gets no node even where the repo declares the type.
            outside = [
                imp
                for imp in (parsed.imports if parsed else ())
                if imp.resolved_file or not self._java_fqn_in_repo(imp.module_path)
            ]
            held = (file_path, java_imports(outside), params, {})
            self._java_imports_held = held
        return held[1], held[2], held[3]

    def _java_external_type(self, file_path: str, scope_id: str, written: str) -> BoundType | None:
        """The non-repo type *written* names in *scope_id*, or None.

        A repo type of the name in scope wins: a member type (declared or
        inherited), a type of the file, its package or a repo import, and a
        repo type a wildcard import may bring in. So does a type parameter.
        Ceiling: no symbol is kept for a class declared inside a method, and no
        member of a non-repo superclass is known, so either one named like a
        ``java.lang`` type or a single-type import reads as that type.
        """
        answers = self._java_file_bindings(file_path)[2]
        key = (scope_id, written)
        if key not in answers:
            answers[key] = self._bind_java_external(file_path, scope_id, written)
        return answers[key]

    def _bind_java_external(
        self, file_path: str, scope_id: str, written: str
    ) -> BoundType | None:
        imports, type_parameters, _ = self._java_file_bindings(file_path)
        head = dotted_type_segments(written)[0]
        found = bind_java_type_name(written, imports) if head not in type_parameters else None
        if found is None:
            return None
        if found.binding == "qualified":
            return None if self._java_fqn_in_repo(written) else found
        if self._repo_type_in_scope(file_path, scope_id, head):
            return None
        if found.binding != "explicit" and self._repo_type_visible(file_path, head):
            return None
        # A member type a non-repo superclass declares (``Thread.State``) is
        # in scope by name, ahead of any on-demand import, in a type's body only.
        in_body = scope_id in self._symbols_by_id
        if found.binding == "wildcard" and in_body and self._java_extends_outside_repo(file_path):
            return None
        return found

    def _java_extends_outside_repo(self, file_path: str) -> bool:
        """Whether a class of the file, or a repo parent of one, extends or
        implements a non-repo type that may declare members (``java.lang.Object``
        -like parents aside), so its inherited member types and methods are names
        no import explains.

        Ceiling: one repo parent up and no further, because an incremental update
        re-reads a file when a name it spells changes, and it spells no
        grandparent. An anonymous class's parent is not read either.
        """
        parents = self._java_parent_files(file_path)
        return None in parents or any(None in self._java_parent_files(p) for p in parents if p)

    def _java_parent_files(self, file_path: str) -> frozenset[str | None]:
        """The repo files declaring the parents of the file's classes, None for a
        parent that is no visible repo type."""
        cache = getattr(self, "_java_parent_files_by_file", None)
        if cache is None:
            cache = self._java_parent_files_by_file = {}
        if file_path not in cache:
            cache[file_path] = frozenset(self._read_java_parent_files(file_path))
        return cache[file_path]

    def _read_java_parent_files(self, file_path: str) -> Iterator[str | None]:
        parsed = self._parsed_files.get(file_path)
        parents = {bare_type_name(h.parent_name) for h in (parsed.heritage if parsed else ())}
        for parent in sorted(parents - get_builtin_parents("java")):
            type_id = self._visible_top_level_type(file_path, parent)
            yield file_of_symbol(type_id) if type_id is not None else None

    def _java_fqn_in_repo(self, fqn: str) -> bool:
        """Whether a fully qualified name is a repo type, or a member of one."""
        index = self._get_jvm_index()
        return index is not None and bool(
            index.files_for_fqn(fqn) or index.files_for_member_fqn(fqn)
        )

    def _repo_type_in_scope(self, file_path: str, scope_id: str, name: str) -> bool:
        """Whether *scope_id* sees a repo type *name*, a member type included.

        The lookup runs only when the repo declares a type of the name.
        """
        return (
            bool(self._declared_types_named(name))
            and self._java_class_named(file_path, scope_id, name) is not None
        )

    def _repo_type_visible(self, file_path: str, name: str) -> bool:
        """Whether a repo type *name* is visible in *file_path* without a
        single-type import: a top-level one of its own, its package or a wildcard
        import, or a member of a type imported with ``Outer.*``."""
        return bool(self._wildcard_member_types(file_path, name)) or any(
            identity[0] == make_symbol_id(path, name)
            and (
                self._same_jvm_package(path, file_path)
                or self._visible_java_type(file_path, name, path)
            )
            for path, identity, _ in self._declared_types_named(name)
        )

    def _java_static_member(self, file_path: str, name: str) -> tuple[BoundType, str] | None:
        """``(declaring type, member)`` a single static import of a non-repo type binds *name* to."""
        # An inherited method of that name would win, ``Object``'s in every class.
        if name in _OBJECT_METHODS or self._java_extends_outside_repo(file_path):
            return None
        return self._java_file_bindings(file_path)[0].members.get(name)

    def _java_import_rows(self, file_path: str) -> tuple[tuple[int, str, BoundType, str], ...]:
        """One ``(line, local name, target, member)`` per import of non-repo code."""
        return self._java_file_bindings(file_path)[0].rows
