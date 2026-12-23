"""What JavaScript declares by assigning it, where a module loads.

``app.run = function`` adds to the object *app* holds, as a namespace of that name would.
``Foo.prototype.run = function`` makes *Foo* a class with a method, beside the function it
is. ``exports.run = function`` is an export.

Ceiling: only names of the module are followed, so ``const proto = Foo.prototype`` and what
a function wrapped around the file assigns say nothing.
"""

from __future__ import annotations

from typing import Any

from ...type_engine.facts import Expr
from .typescript_body import BodyReader
from .typescript_expr import FUNCTION_VALUES, unwrapped
from .typescript_scope import Var, named, text


class AssignedReader(BodyReader):
    """Reads assignments that declare something."""

    # Hooks of the reader of definitions.

    def in_module(self) -> bool:
        """Whether what is read here runs when the module loads."""
        raise NotImplementedError

    def constructor_of(self, name: str, var: Var) -> str:
        """The class that the function *name* is, by its place."""
        raise NotImplementedError

    def object_of(self, name: str, var: Var) -> tuple[str, Expr]:
        """The object that has what is assigned to *name*, and what ``this`` is in it."""
        raise NotImplementedError

    def assigned_function(
        self, node: Any, name: str, owner: str, this: Expr, mods: tuple[str, ...] = ()
    ) -> Expr:
        raise NotImplementedError

    def exported_name(self) -> Any:
        """The name *X* of ``module.exports = X`` above: what is put on the exports after
        it is put on *X*."""
        raise NotImplementedError

    def class_members(self, node: Any, place: str) -> None:
        """The properties of the object *node*, as members of the class at *place*."""
        raise NotImplementedError

    def extends(self, place: str, base: Any) -> None:
        """The class at *place* inherits what instances of the value *base* have."""
        raise NotImplementedError

    # ----------------------------------------------------------------------

    def _read_assignment_expression(self, node: Any, wanted: Expr) -> Expr:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        if left.type != "member_expression" or not self.in_module():
            return super()._read_assignment_expression(node, wanted)
        if right.type in FUNCTION_VALUES:
            value = self._assigned(node, left)
            if value is not None:
                self.assign(left, value)
                return value
        elif (place := self._prototype(left)) is not None:
            if right.type == "object":
                self.class_members(right, place)
                return None
            self._prototype_from(place, right)
        return super()._read_assignment_expression(node, wanted)

    def _assigned(self, node: Any, left: Any) -> Expr:
        name, holder = text(left.child_by_field_name("property")), left.child_by_field_name("object")
        place = self._prototype(holder)
        if place is not None:
            return self.assigned_function(node, name, place, ("this", place, False))
        whole = self.exported_name() if text(holder) == "module.exports" else None
        if whole is None and self.is_exports(holder):
            return self.assigned_function(node, name, "", None)
        holder = whole or holder
        var = self._own(holder)
        if var is None:
            return None
        held = self.unit.defs[var.held[0]] if var.held else None
        if held is not None and held[0] == "class":
            return self.assigned_function(node, name, held[1], ("this", held[1], True), ("static",))
        owner, this = self.object_of(text(holder), var)
        return self.assigned_function(node, name, owner, this)

    def is_exports(self, node: Any) -> bool:
        """Whether *node* is the object a CommonJS module exports, or ``const api =
        module.exports``."""
        written = text(node)
        if written in ("exports", "module.exports"):
            return self.variable(written.partition(".")[0]) is None
        var = self._own(node)
        return bool(var is not None and var.held and self.unit.defs[var.held[0]] == ("global", "exports"))

    def _own(self, node: Any) -> Var | None:
        """The variable of the module that *node* names, unless it is an import."""
        found = self.variable(text(node)) if node.type == "identifier" else None
        if found is None or found[0].up is not None or found[1].fixed is not None:
            return None
        return found[1]

    def _prototype(self, node: Any) -> str | None:
        """The class whose instances have what is put on ``Foo.prototype``."""
        if node.type != "member_expression" or text(node.child_by_field_name("property")) != "prototype":
            return None
        holder = node.child_by_field_name("object")
        var = self._own(holder)
        if var is None or not var.held:
            return None
        held = self.unit.defs[var.held[0]]
        if held is not None and held[0] == "class":
            return str(held[1])
        return self.constructor_of(text(holder), var) if held is not None and held[0] == "def" else None

    # -- What a constructor inherits ---------------------------------------

    def _prototype_from(self, place: str, node: Any) -> None:
        """``Foo.prototype = Object.create(Base.prototype)`` or ``= new Base()``."""
        node = unwrapped(node)
        if node.type == "new_expression":
            self.extends(place, node.child_by_field_name("constructor"))
        elif node.type == "call_expression" and text(node.child_by_field_name("function")) == "Object.create":
            given = named(node.child_by_field_name("arguments"))
            self._extends_prototype(place, given[0] if given else None)

    def _extends_prototype(self, place: str, node: Any) -> None:
        if (
            node is not None
            and node.type == "member_expression"
            and text(node.child_by_field_name("property")) == "prototype"
        ):
            self.extends(place, node.child_by_field_name("object"))

    def _read_call_expression(self, node: Any, wanted: Expr) -> Expr:
        """``util.inherits(Foo, Base)`` and ``Object.setPrototypeOf(Foo.prototype, ...)`` too."""
        value = super()._read_call_expression(node, wanted)
        arguments = node.child_by_field_name("arguments")
        if self.in_module() and arguments.type == "arguments" and len(given := named(arguments)) == 2:
            called = text(node.child_by_field_name("function"))
            if called.rpartition(".")[2] == "inherits":
                var = self._own(given[0])
                held = self.unit.defs[var.held[0]] if var is not None and var.held else None
                if var is not None and held is not None and held[0] == "def":
                    self.extends(self.constructor_of(text(given[0]), var), given[1])
            elif called == "Object.setPrototypeOf" and (place := self._prototype(given[0])) is not None:
                self._extends_prototype(place, given[1])
        return value


__all__ = ["AssignedReader"]
