"""What a PHP repo declares, asked by class, function and member.

Nothing here opens a body. A property or function that writes no type holds an
expression in the header of its file, evaluated once, on the first question.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import cache, cached_property
from typing import Any, NamedTuple

from ...definitions import NEVER, arms, join
from ...facts import REST, Expr, TRef
from ...frontend import Place
from ...index import Ancestor, Ancestors, Hit, Index, MemberInfo, TypeInfo
from ...types import NULL, Type, parameters_in, substitute
from .names import BY_REF, FUNCTIONS, GIVEN, MIXIN, WRITES
from .values import (
    BOTH,
    EMPTY,
    MISSING,
    full_name,
    is_array,
    is_both,
    is_class,
    is_object,
    is_scalar,
    is_static,
    scalar,
    static_of,
    vague,
)

#: More classes using a trait than this, and what its ``$this`` is stays unknown.
_MAX_USERS = 24
_TRAVERSABLE = "~|traversable"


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
        shipped: Callable[[str], bool] = lambda _path: True,
    ) -> None:
        self.index = index
        #: Whether the file of that path is production code.
        self._shipped = cache(shipped)
        #: What files of the repo declare that could not be read, by simple name.
        self._unread = unread
        #: The value of an expression in the header, read where the member stands.
        self.evaluate = evaluate

    # -- Names -------------------------------------------------------------

    def named_all(self, full: str) -> list[TypeInfo]:
        """Every class of that full name, the bundled one only where the repo has none."""
        space, _, name = full.rpartition("\\")
        found = [
            info
            for info in self.index.declared(name, 0)
            if info.space == space and info.kind != "functions"
        ]
        return [info for info in found if not info.library] or found

    def _meant(
        self, space: str, declared: list[Any], home: Callable[[Any], str], at: Place | None
    ) -> Any:
        """The one of those *declared* in *space* that code at *at* means: that of its own
        file, else the only one that is production code. A test may load a stand-in."""
        if len(declared) == 1:
            (one,) = declared
            # What a test declares may stand in for a class or function of PHP itself.
            sure = space or at is None or self._shipped(home(one)) or not self._shipped(at.path)
            return one if sure else None
        own = [one for one in declared if at is not None and home(one) == at.path]
        if not own and (at is None or self._shipped(at.path)):
            own = [one for one in declared if self._shipped(home(one))]
        return own[0] if len(own) == 1 else None

    def named(self, full: str, args: tuple[Type, ...], at: Place | None = None) -> Type:
        """The class of that full name as code at *at* means it, None for several or one
        that could not be read."""
        declared = self.named_all(full)
        unread = full.rpartition("\\")[2] in self._unread
        if not declared and not unread:
            return ("x", full, args)
        info = self._meant(full.rpartition("\\")[0], declared, lambda one: one.home, at)
        if info is None or (info.library and unread):
            return None
        if not args:
            return ("c", info.key, ())
        count = len(self.index.parameters(info))
        # ``Collection<User>`` names the last of ``TKey, TValue``.
        lacking = (None,) * (count - len(args))
        return ("c", info.key, (*lacking, *args)[:count])

    def functions(self, names: Iterable[str]) -> list[MemberInfo] | None:
        """Every function by the first of *names* there is one of, None for one that could
        not be read."""
        for full in names:
            space, _, name = full.rpartition("\\")
            held = self._functions.get(space, {}).get(name, ())
            own = [one for one in held if not one.library] or list(held)
            if own:
                return own
            if name in self._unread:
                return None
        return []

    @cached_property
    def _functions(self) -> Mapping[str, Mapping[str, list[MemberInfo]]]:
        """The functions of each namespace, by name."""
        found: dict[str, dict[str, list[MemberInfo]]] = {}
        for info in self.index.declared(FUNCTIONS, 0):
            held = found.setdefault(info.space, {})
            for name, members in info.members.items():
                # The arms of an ``if`` that declare it are one function.
                held.setdefault(name.removesuffix("()"), []).append(members[0])
        return found

    def function(self, names: Sequence[str], at: Place) -> Type:
        """What a call at *at* of a function by one of *names* runs."""
        held = self.functions(names)
        if held is None:
            return None
        if not held:
            return ("x", f"{names[-1]}()", ())
        member = self._meant(held[0].place.space, held, lambda one: one.place.path, at)
        return ("b", member.id, None, None) if member is not None else None

    def is_by_ref(self, name: str) -> bool:
        """Whether some function *name* takes a variable of the caller itself."""
        return name in self._by_ref

    @cached_property
    def _by_ref(self) -> frozenset[str]:
        return frozenset(
            name.removesuffix("()")
            for info in self.index.types.values()
            for name, held in info.members.items()
            if any(param.mode == BY_REF for one in held for param in one.decl.params)
        )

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
                return ("c", f"{at.path}|{ref[1]}", ())
            case "tparam":
                if ref[1] in at.params:
                    return at.params[ref[1]]
                return ("v", at.owner.key, ref[1]) if at.owner is not None else None
            case "union":
                return self._united([resolve(arm, at) for arm in ref[1]])
            case "said":
                return self._said(self._united([resolve(arm, at) for arm in ref[1]]))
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
                return self._documented(resolve(ref[1], at), resolve(ref[2], at))
        return None

    def _said(self, t: Type) -> Type:
        """The union *t* of a docblock. One that names a class and its own interface means
        an object that is both, of which the interface says what may be called."""
        for wide in arms(t):
            info = self.index.info(wide)
            if info is None or info.kind != "interface":
                continue
            below = [a for a in arms(t) if a != wide and is_class(a) and self.subclass(a, wide)]
            if below:
                rest = [a for a in arms(t) if a != wide and a not in below]
                return join([("x", BOTH, (wide, *below)), *rest])
        return t

    def _documented(self, native: Type, doc: Type) -> Type:
        """What the code writes, as far as the docblock says more of it. A docblock that
        contradicts the code is out of date."""
        if doc is None or native is None:
            return native if doc is None else doc
        written = arms(native)
        objects = [a for a in written if is_object(a)]
        if not objects and not all(a == NULL or is_scalar(a) for a in written):
            return doc  # an array, or anything that can be looped over
        kept = [
            a for a in arms(doc) if not is_object(a) or any(self._refines(a, n) for n in objects)
        ]
        if objects and not any(is_object(a) for a in kept):
            return native
        return join(kept) if kept else native

    def _refines(self, doc: Any, native: Any) -> bool:
        if native[0] == "f" or doc[0] == "f":
            return bool(native[0] == doc[0])
        below = self.subclass(doc, native)
        if below is None:
            # The name of no class there is, where the code names one, is a mistake.
            return doc[0] != "x" or is_both(doc) or not is_class(native)
        info = self.index.info(doc)
        # A test double is declared as the class it stands for, and is both.
        return below or (info is not None and info.library and info.kind == "interface")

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
        gaps: list[int] = []
        unknown = False
        for base in self._bases(info):
            if base is not None and base[1] == info.key:
                unknown = True
                continue
            if base is None or base[0] not in ("c", "x"):
                gaps.append(len(found))
                unknown = True
                continue
            above = self.index.ancestors(substitute(base, fixed))
            if above.gap is not None:
                gaps.append(len(found) + above.gap)
            unknown = unknown or above.unknown
            _add(found, above.chain)
        chain = tuple(found.values())
        gap = min(gaps[0], len(chain)) if gaps else None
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
        if is_both(t):
            held = [self.subclass(one, of) for one in t[2]]
            return True if True in held else None if None in held else False
        if is_scalar(t) or is_array(t) or t == NULL or is_scalar(of):
            return False
        if t[0] == "f":
            return of[0] == "f" or of[1] == "closure"
        return self._derives(t, of) if t[0] in ("c", "x") and of[0] in ("c", "x") else None

    def _derives(self, t: Any, of: Any) -> bool | None:
        """:meth:`subclass` of two classes."""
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
        if is_both(held):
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
        declared = self._declared(t, hits, sure)
        info = self.index.info(t)
        if info is not None and info.kind == "trait" and _is_open(declared):
            # The classes that use it have it, or are to.
            users = self._agreed(info, name)
            return users if isinstance(users, Found) or declared == MISSING else declared
        if declared != MISSING:
            return declared
        lent = self._lent(t, name)
        if lent is not None:
            return lent
        if self.index.ancestors(t).unknown:
            return None
        if unseen:
            return ("x", f"{full_name(t[1])}::{name}", ())
        return MISSING

    def _declared(self, t: Any, hits: tuple[Hit, ...], sure: int) -> Found | Type:
        """The first of *hits* that a class of *t* has, with the types of the docblock that
        declares it again further down. None where code nobody read may have it first."""
        documented: Found | None = None
        asked: Found | None = None
        for place, hit in enumerate(hits):
            decl, owner = hit.member.decl, hit.member.owner
            assert owner is not None
            found = self._found(t, hit.member, owner)
            if decl.kind == "alias":
                aliased = self._aliased(hit.member)
                if isinstance(aliased, Found):
                    return aliased
            elif "doc" in decl.mods:
                documented = documented or found
            elif _is_asked_for(hit.member):
                # It asks for the member, which a parent may have.
                asked = asked or found
            elif place >= sure and _is_own_interface(owner) and t[1] != owner.key:
                return documented
            elif documented is not None:
                return found._replace(typed=documented.member, typed_fixed=documented.fixed)
            else:
                return found
        return documented or asked or MISSING

    def _found(self, t: Type, member: MemberInfo, owner: TypeInfo) -> Found:
        seen = next(a.type for a in self.index.ancestors(t).chain if a.info is owner)
        return Found(member, self.fixed(owner, seen))

    def _lent(self, t: Type, name: str) -> Found | None:
        """The member *name* of a type that a docblock mixes into *t* or an ancestor."""
        for above in self.index.ancestors(t).chain:
            for mixin in self.index.own(above.info, MIXIN) if above.info is not None else ():
                source = self.index.written_return(mixin)
                fixed = self.fixed(above.info, above.type) if above.info is not None else {}
                source = self.received(source, fixed, t)
                found = self.find(source, name) if source is not None else None
                if isinstance(found, Found):
                    return found if found.lent is not None else found._replace(lent=source)
        return None

    def reaches(self, t: Type, name: str, exact: bool) -> bool:
        """Whether *t*, which has *name* from outside the repo, may still run the repo's:
        a ``__call`` stands in for it, which runs a macro too, or a subclass declares it.
        *exact* is a class written by name."""
        held = self.seen(t)
        if held is None or held[0] not in ("c", "x"):
            return False
        if is_both(held):
            return any(self.reaches(one, name, exact) for one in held[2])
        key = ("reaches", held, name, exact)
        return self.index.answer(key, lambda: self._reaches(held, name, exact), False)

    def _reaches(self, held: Any, name: str, exact: bool) -> bool:
        magic = self.find(held, "__callstatic()" if exact else "__call()")
        if isinstance(magic, Found) and not isinstance(self.find(held, name), Found):
            return True
        return not exact and self.index.declared_below(held, full_name(held[1]), name)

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
            if one is None or one == MISSING:
                return None
            found[one.member.id if isinstance(one, Found) else ""] = one
        return next(iter(found.values())) if len(found) == 1 else None

    def result(self, found: Found, receiver: Type, exact: bool = False) -> Type:
        """What *found* holds or returns, read on *receiver*. Type parameters of its own
        are still open. *exact* leaves out what classes below make of it."""
        t = self.held(found.typed, exact) if found.typed is not None else None
        fixed = found.typed_fixed if t is not None else found.fixed
        if t is None:
            t = self.held(found.member, exact)
        return self.received(t, fixed, found.lent or receiver)

    def chosen(self, found: Found, ref: TRef, receiver: Type) -> Type:
        """:meth:`result` where a call has settled the return type to be *ref*."""
        member, fixed = found.member, found.fixed
        if found.typed is not None:
            member, fixed = found.typed, found.typed_fixed
        t = self.index.resolve(ref, member.place)
        return self.received(t, fixed, found.lent or receiver)

    def received(self, t: Type, fixed: Mapping[Any, Type], receiver: Type) -> Type:
        """*t* with its type parameters *fixed*, where ``static`` is the class it was called
        on. A ``static`` among *fixed* that is no class of the receiver's is the caller's."""
        if t is None or receiver is None:
            return substitute(t, fixed)

        def its_own(p: Any) -> bool:
            info = self.index.types.get(p[1])
            return info is not None and self.subclass(receiver, self.index.instance(info)) is True

        inner = {
            p: s for p, v in fixed.items() if (s := [q for q in parameters_in(v) if is_static(q)])
        }
        given = {
            p: substitute(fixed[p], {q: receiver for q in statics if its_own(q)})
            for p, statics in inner.items()
        }
        own = {p: receiver for p in parameters_in(t) if is_static(p)}
        return substitute(t, {**fixed, **given, **own})

    def held(self, member: MemberInfo, exact: bool = False) -> Type:
        """What *member* holds or returns, as its own class sees it."""

        def compute() -> Type:
            decl = member.decl
            t = self.index.written_return(member)
            if decl.kind == "const":
                return t if t is not None else self.evaluate(member, decl.value)
            if not vague(t):
                return self._filled(t, member)
            if not vague(above := self._promised(member)):
                return above
            worked_out = self.evaluate(member, decl.value)
            if worked_out in (None, NEVER, EMPTY):
                return t
            return join([worked_out, *(() if exact else self._held_below(member))])

        return self.index.answer(("held", member.id, exact), compute, None)

    def _promised(self, member: MemberInfo) -> Type:
        """The type written for *member*, or for what it overrides."""

        def compute() -> Type:
            t = self.index.written_return(member)
            above = self._inherited(member) if vague(t) else None
            return t if above is None else substitute(self._promised(above.member), above.fixed)

        return self.index.answer(("promised", member.id), compute, None)

    def _filled(self, t: Any, member: MemberInfo) -> Type:
        """*t*, which *member* writes without type arguments, with those that its body gives
        (``: BelongsTo { return $this->belongsTo(User::class); }``)."""
        if member.decl.value is None or t[0] != "c" or any(t[2]):
            return t
        info = self.index.info(t)
        if info is None or not self.index.parameters(info):
            return t
        made = self.evaluate(member, member.decl.value)
        return made if made is not None and made[:2] == t[:2] else t

    def _held_below(self, member: MemberInfo) -> list[Type]:
        """What the classes below give *member*, for which nobody writes a type."""
        owner, mods = member.owner, member.decl.mods
        if owner is None or owner.kind == "functions" or owner.library or "final" in mods:
            return []
        if "private" in mods and owner.kind != "trait":
            return []
        held: list[Type] = []
        for below in self.index.below(self.index.instance(owner), full_name(owner.key)):
            info = self.index.info(below)
            if info is None:
                continue
            held += [self.held(one, True) for one in self.index.own(info, member.name)]
            for one in self.index.own(info, f"{GIVEN}{member.name}"):
                held.append(self.evaluate(one, one.decl.value))
        return held

    def writes(self, t: Any, name: str) -> bool:
        """Whether the function *t* may write the property *name* of its own object, or,
        for the call of a method, any that it reads."""
        if t is None:
            return True
        member = self.index.member(t[1]) if t[0] == "b" else None
        written = self._written(member) if member is not None else frozenset()
        return bool(written) if name.endswith("()") else name in written

    def _written(self, member: MemberInfo) -> frozenset[str]:
        """The properties of its object that *member* writes, or a method it calls does."""
        owner = member.owner
        if owner is None:
            return frozenset()

        def compute() -> frozenset[str]:
            found: set[str] = set()
            for listed in self.index.own(owner, WRITES):
                effects: Any = listed.decl.value
                for name, writes, runs in effects:
                    if name != member.name:
                        continue
                    found.update(writes)
                    for run in runs:
                        called = self.find(self.index.instance(owner), run)
                        if isinstance(called, Found):
                            found |= self._written(called.member)
            return frozenset(found)

        return self.index.answer(("written_by", member.id), compute, frozenset())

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
            elif is_both(arm):
                read.append(next((t for t in map(self.element, arm[2]) if t is not None), None))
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


def _add(found: dict[str, Ancestor], chain: Iterable[Ancestor]) -> None:
    """Puts what a base brings behind *found*. Of one named twice the one with type
    arguments counts."""
    for one in chain:
        key = one.type[1] if one.type is not None else ""
        held = found.get(key)
        if held is None:
            found[key] = one._replace(depth=one.depth + 1)
        elif _has_arguments(one) and not _has_arguments(held):
            found[key] = one._replace(depth=held.depth)


def _has_arguments(one: Ancestor) -> bool:
    return one.type is not None and bool(one.type[2])


def _is_asked_for(member: MemberInfo) -> bool:
    """Whether a trait only demands *member* of the classes that use it."""
    owner = member.owner
    return owner is not None and owner.kind == "trait" and "abstract" in member.decl.mods


def _is_own_interface(info: TypeInfo) -> bool:
    return info.kind == "interface" and not info.library


def _is_open(found: Found | Type) -> bool:
    """Whether *found* is no member, or one without a body."""
    return found == MISSING or (isinstance(found, Found) and "abstract" in found.member.decl.mods)
