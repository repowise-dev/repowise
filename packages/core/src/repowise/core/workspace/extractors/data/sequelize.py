"""Sequelize models: ``sequelize.define``, ``Model.init`` and sequelize-typescript ``@Table``.

A ``tableName`` option names the table. Without one Sequelize derives it
from the model name (``define``'s first argument, ``modelName``, else the
class): kept as is under ``freezeTableName``, otherwise pluralized (a name
already ending in ``s`` is left alone) and snake-cased when ``underscored``
is set. ``define`` counts only on a Sequelize connection: a receiver named
for it, or one the file binds to ``new Sequelize(...)``.

Ceiling: a connection-wide ``define: { freezeTableName: true }`` set in
another file is not seen, so those models read as pluralized.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from repowise.core.workspace.origins import ContractOrigin

from ..base import ScanContext, line_at
from ..calls import Call, call_sites, code_matches, decorated_member, file_strings, receiver_name
from ..langs import JS_TS
from ..strings import Arg, call_arguments, match_paren, select_argument
from .dialect import dedup_emit
from .names import pluralize, snake_case

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..calls import FileStrings

_SEQUELIZE = ("sequelize",)
_DEFINE = Call(re.compile(r"\.\s*define\s*\("), JS_TS, _SEQUELIZE)
# `User.init(attributes, { sequelize, ... })`: the options name the connection.
_INIT = Call(re.compile(r"\.\s*init\s*\("), JS_TS, _SEQUELIZE)
_CONNECTION_RE = re.compile(r"(?<![\w$])sequelize(?![\w$])")
_BOUND_RE = re.compile(r"(?P<name>[A-Za-z_$][\w$]*)\s*=\s*new\s+Sequelize\s*\(")
_CLASS_RE = re.compile(r"\bclass\s+(?P<name>[A-Za-z_$][\w$]*)")
# sequelize-typescript: `@Table` bare or with options, above the model class.
_TABLE_DECORATOR_RE = re.compile(r"@Table\b\s*(?P<paren>\()?")
_FIRST = Arg(pos=0)


def _flag(options: list[str], key: str) -> bool:
    return select_argument(options, Arg(keys=(key,))) == ["true"]


def _table(model: str, options: list[str], strings: FileStrings) -> tuple[str, float] | None:
    """The table a model's options give it, with how sure; ``None`` when unreadable."""
    names, refused = strings.resolve(options, Arg(keys=("tableName",)))
    if refused:
        return None
    schemas, _ = strings.resolve(options, Arg(keys=("schema",)))
    schema = f"{schemas[0]}." if schemas else ""
    if names:
        return schema + names[0], ContractOrigin.EXPLICIT_TABLE
    modelled, refused = strings.resolve(options, Arg(keys=("modelName",)))
    if refused:
        return None
    name = modelled[0] if modelled else model
    if not _flag(options, "freezeTableName"):
        if not name.endswith("s"):
            name = pluralize(name)
        if _flag(options, "underscored"):
            name = snake_case(name)
    return schema + name, ContractOrigin.NAME_CONVENTION


class SequelizeDialect:
    name = "sequelize"
    extensions = JS_TS
    requires = _SEQUELIZE

    def extract(self, ctx: ScanContext) -> list[Contract]:
        content = ctx.content
        connections = {"sequelize", *(m.group("name") for m in _BOUND_RE.finditer(content))}
        found: list[tuple[str, float, int]] = []
        for call, args, m, strings in call_sites(ctx, (_DEFINE, _INIT)):
            receiver = receiver_name(content, m.start())
            if receiver is None:
                continue
            if call is _DEFINE:
                if receiver not in connections:
                    continue  # `customElements.define`, an i18n `define`
                models, refused = strings.resolve(args[:1], _FIRST)
                if refused or not models:
                    continue
                table = _table(models[0], args[2:3], strings)
            else:
                if len(args) < 2 or not _CONNECTION_RE.search(args[1]):
                    continue  # some other `init`
                if receiver in ("super", "this"):
                    # `static init(s) { return super.init(attrs, { sequelize: s }) }`
                    classes = list(_CLASS_RE.finditer(content, 0, m.start()))
                    if not classes:
                        continue
                    receiver = classes[-1].group("name")
                table = _table(receiver, args[1:2], strings)
            if table is not None:
                found.append((*table, line_at(content, m.start())))
        if "sequelize-typescript" in content:
            found.extend(self._decorated(ctx))
        return dedup_emit(ctx, self.name, found)

    def _decorated(self, ctx: ScanContext) -> list[tuple[str, float, int]]:
        content = ctx.content
        strings = file_strings(ctx)
        out: list[tuple[str, float, int]] = []
        for m in code_matches(ctx, _TABLE_DECORATOR_RE):
            member = decorated_member(content, m.start())
            if member is None or member.group("cls") is None or strings is None:
                continue
            options: list[str] = []
            if m.group("paren"):
                close = match_paren(content, m.start("paren"))
                options = (call_arguments(content, m.start("paren"), close) or [])[:1] if close >= 0 else []
            table = _table(member.group("name"), options, strings)
            if table is not None:
                out.append((*table, line_at(content, m.start())))
        return out
