"""What a PHP repo declares, asked by class, function and member.

Nothing here opens a body. A property or function that writes no type holds an
expression in the header of its file, evaluated once, on the first question.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any, NamedTuple

from ...definitions import NEVER, arms, join
from ...facts import REST, Expr, TRef
from ...frontend import Place
from ...index import Ancestor, Ancestors, Index, MemberInfo, TypeInfo
from ...types import NULL, Type, parameters_in, substitute
from .names import FUNCTIONS, MIXIN
from .values import (
    BOTH,
    EMPTY,
    MISSING,
    full_name,
    is_array,
    is_object,
    is_scalar,
    is_static,
    scalar,
    static_of,
    vague,
)

#: More classes using a trait than this, and what its ``$this`` is stays unknown.
_MAX_USERS = 24
_TRAVERSABLE = "~|Traversable"


class Found(NamedTuple):
    """A member as *receiver* has it."""

    member: MemberInfo
    #: What the receiver fixes the type parameters of the member's class to.
    fixed: Mapping[Any, Type]
    #: The member whose types say more, where a docblock redeclares it.
    typed: MemberInfo | None = None
    typed_fixed: Mapping[Any, Type] = {}
    #: The type a docblock mixes in that has it: what its ``static`` is, not the receiver.
    lent: Type = None


class Program:
    """The questions of PHP's front end, each put to the :class:`Index`."""

    def __init__(
        self,
        index: Index,
        evaluate: Callable[[MemberInfo, Expr], Type],
        unread: frozenset[str] = frozenset(),
    ) -> None:
        self.index = index
        #: What files of the repo declare that could not be read, by simple name.
        self._unread = unread
        #: The value of an expression in the header, read where the member stands.
        self.evaluate = evaluate

    # -- Names -------------------------------------------------------------

    def _named(self, full: str) -> Any:
        """The one class of that full name, None for none, :data:`MISSING` for several or
        one that could not be read."""
        space, _, name = full.rpartition("\\")
        library = None
        for info in self.index.declared(name, 0):
            if info.space != space or info.kind == "functions":
                continue
            if not info.library:
                return info if len(info.fragments) == 1 else MISSING
            library = info
        return MISSING if library is None and name in self._unread else library

    def named(self, full: str, args: tuple[Type, ...]) -> Type:
        info = self._named(full)
        if info is None:
            return ("x", full, args)
        if info == MISSING:
            return None
        if not args:
            return ("c", info.key, ())
        count = len(self.index.parameters(info))
        # ``Collection<User>`` names the last of ``TKey, TValue``.
        lacking = (None,) * (count - len(args))
        return ("c", info.key, (*lacking, *args)[:count])

    def function(self, names: Iterable[str]) -> Type:
        """What a call of a function by one of *names* runs, the first there is."""
        full = ""
        for full in names:
            space, _, name = full.rpartition("\\")
            for info in self._holders(space):
                held = self.index.own(info, f"{name.lower()}()")
                if len(held) > 1 and not info.library:
                    return None
                if held:
                    return ("b", held[0].id, None, None)
            if name in self._unread:
                return None
        return ("x", f"{full}()", ())

    def _holders(self, space: str) -> list[TypeInfo]:
        found = [i for i in self.index.declared(FUNCTIONS, 0) if i.space == space]
        return sorted(found, key=lambda info: info.library)

    def type_of(self, ref: TRef, at: Place) -> Type:
        """The type *ref* writes, for the forms only PHP has."""
        assert ref is not None
        resolve = self.index.resolve
        match ref[0]:
            case "scalar":
                return scalar(ref[1])
            case "null":
                return NULL
            case "never":
                return NEVER
            case "static":
                return static_of(at.owner.key) if at.owner is not None else None
            case "own":
                return ("c", f"|{ref[1]}", ())
            case "tparam":
                if ref[1] in at.params:
                    return at.params[ref[1]]
                return ("v", at.owner.key, ref[1]) if at.owner is not None else None
            case "union":
                return self._united([resolve(arm, at) for arm in ref[1]])
            case "both":
                found = [resolve(arm, at) for arm in ref[1]]
                return ("x", BOTH, tuple(t for t in found if t is not None)) if any(found) else None
            case "classof":
                return ("y", resolve(ref[1], at))
            case "fn":
                params = tuple(resolve(p, at) for p in ref[1]) if ref[1] is not None else None
                return ("f", params, resolve(ref[2], at), False, None)
            case "if":
                return join([resolve(ref[2], at), resolve(ref[3], at)])
            case "doc":
                return _documented(resolve(ref[1], at), resolve(ref[2], at))
        return None

    def _united(self, types: list[Type]) -> Type:
        """The union *types* write. ``Collection|User[]`` is one collection of users, as
        docblocks wrote it before they had type arguments."""
        listed = [t for t in types if t is not None and t[0] == "a" and t[1] is not None]
        open_ = [t for t in types if t is not None and t[0] == "c" and not t[2]]
        if len(listed) == 1 and len(open_) == 1:
            (array,), (collection,) = listed, open_
            count = len(self.index.parameters(self.index.types[collection[1]]))
            if count:
                filled = (*collection[:2], (*(None,) * (count - 1), array[1]))
                types = [filled, *(t for t in types if t not in (array, collection))]
        return join(types)

    # -- Classes -----------------------------------------------------------

    def parameters(self, info: TypeInfo) -> tuple[Type, ...]:
        decl = info.fragments[0].decl
        return tuple(("v", info.key, bound.param) for bound in decl.bounds)

    def ancestors(self, t: Type) -> Ancestors | None:
        """*t* and its ancestors in the order PHP looks through them: traits, then the
        parent with all of its own, then interfaces."""
        info = self.index.info(t)
        if info is None or t is None:
            return None
        found: dict[str, Ancestor] = {info.key: Ancestor(t, info, 0)}
        fixed = self.fixed(info, t)
        gap: int | None = None
        unknown = False
        for base in self._bases(info):
            if base is None or base[0] not in ("c", "x"):
                gap, unknown = len(found) if gap is None else gap, True
                continue
            above = self.index.ancestors(substitute(base, fixed))
            if above.gap is not None and gap is None:
                gap = len(found) + above.gap
            unknown = unknown or above.unknown
            for one in above.chain:
                key = one.type[1] if one.type is not None else ""
                held = found.get(key)
                if held is None or (
                    one.type is not None
                    and held.type is not None
                    and one.type[2]
                    and not held.type[2]
                ):
                    found[key] = one._replace(depth=one.depth + 1 if held is None else held.depth)
        chain = tuple(found.values())
        if gap is not None:
            gap = min(gap, len(chain))
        return Ancestors(chain, gap is not None, unknown, gap)

    def _bases(self, info: TypeInfo) -> tuple[Type, ...]:
        """What *info* derives from. The type parameters a docblock gives it are its own
        to pass on, and the index knows only those in its key."""
        written = self.index.bases(info)
        params = {p[2]: p for p in self.index.parameters(info) if p is not None}
        if not params:
            return written

        def compute() -> tuple[Type, ...]:
            return tuple(
                self.index.resolve(base, Place(path, line, info.space, info, params))
                for path, line, decl in info.fragments
                for base in decl.bases
            )

        return self.index.answer(("passed", info.key), compute, written)

    def fixed(self, info: TypeInfo, t: Type) -> Mapping[Any, Type]:
        """What *t*, an instance of *info*, fixes its type parameters to. One it leaves
        open is what it is declared to be at least."""
        params = self.index.parameters(info)
        if not params:
            return {}
        args = t[2] if t is not None and len(t[2]) == len(params) else (None,) * len(params)
        return {p: self._bound(p) if a is None else a for p, a in zip(params, args, strict=True)}

    def _bound(self, parameter: Any) -> Type:
        return next(iter(self.index.bounds(parameter)), None)

    def seen(self, t: Type) -> Type:
        """*t* as what can be looked into: ``static`` as its class, a type parameter as
        its bound."""
        for _ in range(4):
            if t is None or t[0] != "v":
                return t
            if is_static(t):
                info = self.index.types.get(t[1])
                return self.index.instance(info) if info is not None else None
            t = self._bound(t)
        return None

    def as_ancestor(self, t: Type, key: str) -> Type:
        """*t* seen as the class *key* it is or derives from."""
        for above in self.index.ancestors(self.seen(t)).chain:
            if above.info is not None and above.info.key == key:
                return above.type
        return None

    def subclass(self, t: Type, of: Type) -> bool | None:
        """Whether every *t* is an *of*, None for not known."""
        t, of = self.seen(t), self.seen(of)
        if t is None or of is None:
            return None
        if t[0] == "x" and t[1] == BOTH:
            held = [self.subclass(one, of) for one in t[2]]
            return True if True in held else None if None in held else False
        if is_scalar(t) or is_array(t) or t == NULL or is_scalar(of):
            return False
        if t[0] == "f":
            return of[1] == "Closure"
        if t[0] not in ("c", "x") or of[0] not in ("c", "x"):
            return None
        if t[1] == of[1]:
            return True
        if t[0] == "x":
            return None
        above = self.index.ancestors(t)
        if any(a.type is not None and a.type[1] == of[1] for a in above.chain):
            return True
        return None if above.unseen else False

    def users(self, trait: TypeInfo) -> tuple[Type, ...] | None:
        """The classes that use *trait*, through other traits too. None where that is not
        known or there are too many."""

        def compute() -> tuple[Type, ...] | None:
            full = f"{trait.space}\\{trait.name}" if trait.space else trait.name
            found: dict[Type, None] = {}
            for info in self.index.derived(full):
                if not any(b is not None and b[1] == trait.key for b in self.index.bases(info)):
                    continue
                if info.kind == "trait":
                    found.update(dict.fromkeys(self.users(info) or ()))
                else:
                    found[self.index.instance(info)] = None
            return tuple(found) if len(found) <= _MAX_USERS else None

        return self.index.answer(("users", trait.key), compute, None)

    # -- Members -----------------------------------------------------------

    def find(self, t: Type, name: str) -> Found | Type:
        """The member *name* of an instance or class *t*: :data:`MISSING` where it has
        none, ``("x", ...)`` where code nobody read has it, None for not known."""
        held = self.seen(t)
        if held is None:
            return None
        if held[0] == "x" and held[1] == BOTH:
            each = [self.find(one, name) for one in held[2]]
            hit = next((one for one in each if isinstance(one, Found)), None)
            return hit or next((one for one in each if one != MISSING), MISSING)
        if held[0] == "x":
            return MISSING if is_scalar(held) else ("x", f"{held[1]}::{name}", ())
        if held[0] != "c":
            return MISSING
        key = ("found", held, name)
        return self.index.answer(key, lambda: self._find(held, name), None)

    def _find(self, t: Any, name: str) -> Found | Type:
        hits, unseen, sure = self.index.members(t, name)
        documented: Found | None = None
        for place, hit in enumerate(hits):
            decl, owner = hit.member.decl, hit.member.owner
            assert owner is not None
            seen = next(a.type for a in self.index.ancestors(t).chain if a.info is owner)
            found = Found(hit.member, self.fixed(owner, seen))
            if decl.kind == "alias":
                aliased = self._aliased(hit.member)
                if isinstance(aliased, Found):
                    return aliased
                continue
            if "doc" in decl.mods:
                documented = documented or found
                continue
            if (
                place >= sure
                and owner.kind == "interface"
                and not owner.library
                and t[1] != owner.key
            ):
                # A parent nobody read implements it.
                break
            if documented is not None:
                return found._replace(typed=documented.member, typed_fixed=documented.fixed)
            return found
        if documented is not None:
            return documented
        info = self.index.info(t)
        if info is not None and info.kind == "trait":
            return self._agreed(info, name)
        lent = self._lent(t, name)
        if lent is not None:
            return lent
        if unseen:
            return ("x", f"{full_name(t[1])}::{name}", ())
        return MISSING

    def _lent(self, t: Type, name: str) -> Found | None:
        """The member *name* of a type that a docblock mixes into *t* or an ancestor."""
        for above in self.index.ancestors(t).chain:
            for mixin in self.index.own(above.info, MIXIN) if above.info is not None else ():
                source = self.index.written_return(mixin)
                fixed = self.fixed(above.info, above.type) if above.info is not None else {}
                source = received(substitute(source, fixed), t)
                found = self.find(source, name) if source is not None else None
                if isinstance(found, Found):
                    return found if found.lent is not None else found._replace(lent=source)
        return None

    def _aliased(self, member: MemberInfo) -> Found | Type:
        assert member.decl.value is not None
        _, traits, name = member.decl.value
        for trait in traits:
            source = self.index.resolve(trait, member.place)
            found = self.find(source, name) if source is not None else None
            if isinstance(found, Found):
                return found
        return None

    def _agreed(self, trait: TypeInfo, name: str) -> Found | Type:
        """What *name* is in every class that uses *trait*, where they agree."""
        users = self.users(trait)
        found = {}
        for user in users or ():
            one = self.find(user, name)
            if not isinstance(one, Found):
                return one if one is not None and one[0] == "x" else None
            found[one.member.id] = one
        return next(iter(found.values())) if len(found) == 1 else None

    def result(self, found: Found, receiver: Type) -> Type:
        """What *found* holds or returns, read on *receiver*. Type parameters of its own
        are still open."""
        t = self.held(found.typed) if found.typed is not None else None
        fixed = found.typed_fixed if t is not None else found.fixed
        if t is None:
            t = self.held(found.member)
        return received(substitute(t, fixed), found.lent or receiver)

    def chosen(self, found: Found, ref: TRef, receiver: Type) -> Type:
        """:meth:`result` where a call has settled the return type to be *ref*."""
        member, fixed = found.member, found.fixed
        if found.typed is not None:
            member, fixed = found.typed, found.typed_fixed
        t = self.index.resolve(ref, member.place)
        return received(substitute(t, fixed), found.lent or receiver)

    def held(self, member: MemberInfo) -> Type:
        """What *member* holds or returns, as its own class sees it."""

        def compute() -> Type:
            decl = member.decl
            t = self.index.written_return(member)
            if not vague(t) or decl.kind == "const":
                return t if t is not None else self.evaluate(member, decl.value)
            inherited = self._inherited(member)
            if inherited is not None and not vague(above := self.result(inherited, None)):
                return above
            worked_out = self.evaluate(member, decl.value)
            return t if worked_out in (None, NEVER, EMPTY) else worked_out

        return self.index.answer(("held", member.id), compute, None)

    def _inherited(self, member: MemberInfo) -> Found | None:
        """The declaration *member* overrides."""
        owner = member.owner
        if owner is None or owner.kind == "functions" or member.name == "__construct()":
            return None
        for above in self.index.ancestors(self.index.instance(owner)).chain[1:]:
            if above.info is None:
                continue
            for one in self.index.own(above.info, member.name):
                if one.decl.kind != "alias":
                    return Found(one, self.fixed(above.info, above.type))
        return None

    def parameter(self, member: MemberInfo, i: int) -> Type:
        """What parameter *i* holds inside *member*."""
        t = self.index.parameter(member, i)
        return ("a", t) if member.decl.params[i].mode == REST else t

    def inherited_parameter(self, member: MemberInfo, i: int) -> Type:
        """A parameter that writes no type has the one of what its function overrides."""
        above = self._inherited(member)
        if above is None or i >= len(above.member.decl.params):
            return None
        return substitute(self.index.parameter(above.member, i), above.fixed)

    # -- Values ------------------------------------------------------------

    def element(self, t: Type) -> Type:
        """What a loop over a *t* gives."""
        read: list[Type] = []
        held = [self.seen(arm) for arm in arms(self.seen(t))]
        # ``Collection|User[]``: the array says what is in the one nobody read.
        listed = any(arm is not None and arm[0] == "a" and arm[1] is not None for arm in held)
        for arm in held:
            if arm is None:
                return None
            if arm[0] == "a":
                read.append(arm[1])
            elif arm[0] == "t":
                read.extend(arm[1])
            elif arm[0] == "c":
                read.append(self._iterated(arm))
            elif not is_scalar(arm) and arm != NULL and not listed:
                return None
        return join(read)

    def _iterated(self, t: Any) -> Type:
        above = self.as_ancestor(t, _TRAVERSABLE)
        if above is not None and above[2] and above[2][-1] is not None:
            return above[2][-1]
        found = self.find(t, "current()")
        if isinstance(found, Found) and not found.member.library:
            return self.result(found, t)
        found = self.find(t, "getiterator()")
        if isinstance(found, Found) and not found.member.library:
            made = self.result(found, t)
            return self.element(made) if made != t else None
        return None


def received(t: Type, receiver: Type) -> Type:
    """*t* where ``static`` is the class it was called on."""
    if t is None or receiver is None:
        return t
    return substitute(t, {p: receiver for p in parameters_in(t) if is_static(p)})


def _documented(native: Type, doc: Type) -> Type:
    """The docblock says more than the code can, unless the code names a class and the
    docblock none."""
    if doc is None:
        return native
    if native is None:
        return doc
    if any(is_object(a) for a in arms(native)) and not any(is_object(a) for a in arms(doc)):
        return native
    return doc
