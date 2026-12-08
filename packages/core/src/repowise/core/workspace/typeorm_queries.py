"""TypeORM 0.3 statement sites from decorated entities and direct calls.

Resolve repository receivers in their lexical scope. A builder is followed
outwards from createQueryBuilder, so an unknown link or an escaped builder
leaves the table open rather than attributing a partial chain to its creator.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from repowise.core.evidence.statement_join import Clauses, Columns, StatementSite

from .extractors.data.typeorm import _default_table
from .prisma_queries import SUFFIXES, _arg_values, _File, _text_site

ENTITY_RE = re.compile(r"@Entity\s*\(")
PREFILTER_RE = re.compile(
    r"Repository|EntityManager|createQueryBuilder|\bmanager\b|\.\s*query\s*\("
)
_FINDS = {"find", "findBy", "findOne", "findOneBy", "count", "countBy"}
_WRITES = {"insert", "update", "delete", "save"}
_METHODS = _FINDS | _WRITES | {"createQueryBuilder", "query"}
_SCOPES = {
    "statement_block",
    "class_body",
    "program",
    "function_declaration",
    "method_definition",
    "arrow_function",
    "function_expression",
}


def _string(node: Any) -> str | None:
    if node is None or node.type != "string" or b"\\" in node.text:
        return None
    return node.text[1:-1].decode()


def _object(node: Any) -> dict[str, Any] | None:
    """Keep values as syntax nodes. Spreads and computed keys can replace any key."""
    if node is None or node.type != "object":
        return None
    result = {}
    for item in node.named_children:
        if item.type == "comment":
            continue
        if item.type == "shorthand_property_identifier":
            result[item.text.decode()] = item
            continue
        if item.type != "pair":
            return None
        key = item.child_by_field_name("key")
        name = key.text.decode() if key.type == "property_identifier" else _string(key)
        if not name:
            return None
        result[name] = item.child_by_field_name("value")
    return result


def _decorators(node: Any) -> Iterator[tuple[str, list[Any]]]:
    for child in node.named_children:
        if child.type != "decorator":
            continue
        call = child.named_child(0)
        if call is not None and call.type == "call_expression":
            args = _arg_values(call)
            if args is not None:
                yield call.child_by_field_name("function").text.decode(), args


@dataclass
class _Entity:
    table: str
    schema: str | None
    columns: dict[str, str] = field(default_factory=dict)
    generated: set[str] = field(default_factory=set)
    primary: set[str] = field(default_factory=set)
    relations: set[str] = field(default_factory=set)
    foreign_keys: dict[str, str] = field(default_factory=dict)
    incomplete: bool = False

    def fields(self, obj: dict[str, Any] | None) -> frozenset[str] | None:
        if obj is None or not self.columns.keys() >= obj.keys():
            return None
        return frozenset(self.columns[key] for key in obj)


def _entity(cls: Any, args: list[Any]) -> _Entity | None:
    name = cls.child_by_field_name("name")
    if name is None:
        return None
    table = _string(args[0]) if args else None
    options = args[1:] if table else args
    opts = _object(options[0]) if options else {}
    if opts is None or ("schema" in opts and not _string(opts["schema"])):
        return None
    if "name" in opts:
        table = _string(opts["name"])
        if not table:
            return None
    schema = _string(opts.get("schema"))
    entity = _Entity(
        (table or _default_table(name.text.decode())).lower(), schema.lower() if schema else None
    )
    for member in cls.child_by_field_name("body").named_children:
        for kind, params in _decorators(member):
            _column(entity, member, kind, params)
    entity.incomplete |= any(c.type == "class_heritage" for c in cls.named_children)
    return entity


def _column(entity: _Entity, member: Any, kind: str, args: list[Any]) -> None:
    if kind in {"ManyToOne", "OneToMany", "OneToOne", "ManyToMany"}:
        _relation(entity, member, kind, args)
        return
    if kind not in {"Column", "PrimaryColumn", "PrimaryGeneratedColumn"}:
        entity.incomplete |= kind.endswith("Column")
        return
    prop = member.child_by_field_name("name")
    options = _object(args[-1]) if args and args[-1].type != "string" else {}
    if prop is None or prop.type != "property_identifier" or options is None:
        entity.incomplete = True
        return
    key = prop.text.decode()
    column = _string(options["name"]) if "name" in options else key
    if not column or options.keys() & {"select", "insert", "update", "generated", "asExpression"}:
        entity.incomplete = True
        return
    entity.columns[key] = column.lower()
    if kind.startswith("Primary"):
        entity.primary.add(key)
    if kind == "PrimaryGeneratedColumn":
        entity.generated.add(key)


def _relation(entity: _Entity, member: Any, kind: str, args: list[Any]) -> None:
    target = args[0].child_by_field_name("body") if args else None
    related = target.text.decode() if target is not None else "?"
    entity.relations.add(related)
    entity.incomplete |= kind not in {"ManyToOne", "OneToMany"} or any(
        arg.type == "object" for arg in args
    )
    if kind == "ManyToOne":
        prop = member.child_by_field_name("name")
        if prop is None or prop.type != "property_identifier":
            entity.incomplete = True
            return
        entity.foreign_keys[prop.text.decode()] = related


def _resolve_foreign_keys(models: dict[str, _Entity | None]) -> None:
    """TypeORM adds authorId to a Post's projection for author -> User.id.

    Resolve after reading all files. Custom JoinColumn and composite keys
    stay open since their naming cannot be inferred from the property alone.
    """
    for entity in models.values():
        if entity is None:
            continue
        for prop, target in entity.foreign_keys.items():
            related = models.get(target)
            if related is None or related.primary != {"id"} or not prop.isalnum():
                entity.incomplete = True
                continue
            entity.columns[prop] = (prop + "Id").lower()


def _method(call: Any) -> tuple[Any, str]:
    if call is not None and call.type == "call_expression":
        fn = call.child_by_field_name("function")
        if fn is not None and fn.type == "member_expression":
            return fn.child_by_field_name("object"), fn.child_by_field_name(
                "property"
            ).text.decode()
    return None, ""


def _scopes(node: Any) -> Iterator[Any]:
    parent = node.parent
    while parent is not None:
        if parent.type in _SCOPES:
            yield parent
        parent = parent.parent


def _target(args: list[Any] | None) -> str:
    return args[0].text.decode() if args and args[0].type == "identifier" else "?"


def _binding(node: Any) -> tuple[str, str] | None:
    value = node.child_by_field_name("value")
    if _method(value)[1] == "getRepository":
        return "repo", _target(_arg_values(value))
    if value is not None and value.type == "member_expression" and value.text.endswith(b".manager"):
        return "manager", ""
    for kind, args in _decorators(node):
        if kind == "InjectRepository":
            return "repo", _target(args)
    annotation = node.child_by_field_name("type")
    if annotation is not None:
        text = annotation.text.decode()
        if text.strip(": ") == "EntityManager":
            return "manager", ""
        match = re.fullmatch(r":\s*Repository\s*<\s*(\w+)\s*>", text)
        if match:
            return "repo", match[1]
    return None


def _bindings(file: _File) -> dict[tuple[Any, str], tuple[str, str] | None]:
    bindings = {}
    for node in file.walk():
        if node.type not in {
            "variable_declarator",
            "required_parameter",
            "public_field_definition",
        }:
            continue
        name = node.child_by_field_name("name") or node.child_by_field_name("pattern")
        if name is None:
            continue
        key = file.text(name)
        scope = next(_scopes(node), None)
        bound = _binding(node)
        if node.type != "public_field_definition":
            bindings[scope, key] = bound
        if node.type == "public_field_definition" or any(
            c.type == "accessibility_modifier" for c in node.named_children
        ):
            owner = next((s for s in _scopes(node) if s.type == "class_body"), None)
            bindings[owner, "this." + key] = bound
    _invalidate_reassignments(file, bindings)
    return bindings


def _invalidate_reassignments(file: _File, bindings: dict) -> None:
    """A reassignment can change the table even for calls in a nested closure."""
    for node in file.walk():
        if node.type != "assignment_expression":
            continue
        left = node.child_by_field_name("left")
        if left is None or left.type not in {"identifier", "member_expression"}:
            continue
        key = file.text(left)
        for scope in _scopes(node):
            binding = (scope, key)
            if binding in bindings:
                if bindings[binding] is not None:
                    bindings[binding] = ("repo", "?")
                break


def _receiver(call: Any, receiver: Any, bindings: dict) -> tuple[str, str] | None:
    if _method(receiver)[1] == "getRepository":
        return "repo", _target(_arg_values(receiver))
    name = receiver.text.decode()
    for scope in _scopes(call):
        if (scope, name) in bindings:
            return bindings[scope, name]
    if name == "manager" or name.endswith(".manager"):
        return "manager", ""
    if name.endswith("Repository"):
        return "repo", "?"
    return None


def _builder(call: Any, args: list[Any]) -> tuple[str, dict[str, Any]] | None:
    """Read only complete selects with object predicates or alias.column = :param."""
    if len(args) != 1 or not (alias := _string(args[0])):
        return None
    where: dict[str, Any] = {}
    while call.parent is not None and call.parent.type == "member_expression":
        outer = call.parent.parent
        receiver, op = _method(outer)
        if receiver != call:
            return None
        call = outer
        params = _arg_values(call)
        if params is None:
            return None
        if op in {"getOne", "getMany", "getOneOrFail", "getCount"} and not params:
            return ("count" if op == "getCount" else "find"), where
        if op not in {"where", "andWhere"} or not params:
            return None
        if op == "where":
            where.clear()
        fields = _predicate(params[0], alias)
        if fields is None:
            return None
        where.update(fields)
    return None


def _predicate(node: Any, alias: str) -> dict[str, Any] | None:
    if node.type == "object":
        return _object(node)
    match = re.fullmatch(r"\s*" + re.escape(alias) + r"\.(\w+)\s*=\s*:\w+\s*", _string(node) or "")
    return {match[1]: node} if match else None


def _select(
    entity: _Entity, op: str, where: dict[str, Any] | None, selection: Any = None
) -> dict[str, Any] | None:
    filters = entity.fields(where)
    if (
        filters is None
        or where is None
        or any(
            value.type in {"object", "array", "call_expression", "null"} for value in where.values()
        )
    ):
        return None
    count = op in {"count", "countBy"}
    fields = entity.columns if selection is None else _object(selection)
    if selection is not None and (not fields or any(v.type != "true" for v in fields.values())):
        return None
    columns = entity.fields(fields)
    if not columns:
        return None
    # Hydration adds the primary key even if select names only other fields.
    columns |= frozenset(entity.columns[key] for key in entity.primary)
    return dict(
        verb="select",
        filters=Columns(optional=filters),
        columns=None if count else Columns(columns),
        clauses=Clauses(derived=False, computed=count, width=1 if count else len(columns)),
    )


def _find(entity: _Entity, op: str, args: list[Any]) -> dict[str, Any] | None:
    if len(args) > 1:
        return None
    opts = _object(args[0]) if args else {}
    if op.endswith("By"):
        return _select(entity, op, opts)
    if opts is None or opts.keys() - {"where", "select", "take", "skip"}:
        return None
    where = _object(opts["where"]) if "where" in opts else {}
    return _select(entity, op, where, opts.get("select"))


def _write(entity: _Entity, op: str, args: list[Any]) -> list[dict[str, Any]]:
    if len(args) != (2 if op == "update" else 1):
        return []
    if op in {"update", "delete"}:
        criteria = _object(args[0])
        if args[0].type in {"number", "string"} and len(entity.primary) == 1:
            criteria = dict.fromkeys(entity.primary, args[0])
        filters = entity.fields(criteria)
        if not filters:
            return []
        columns = None
        if op == "update":
            changed = entity.fields(_object(args[1]))
            if not changed:
                return []
            columns = Columns(optional=changed)
        return [dict(verb=op, filters=Columns(optional=filters), columns=columns)]

    return _insert_or_save(entity, op, args[0])


def _insert_or_save(entity: _Entity, op: str, row: Any) -> list[dict[str, Any]]:
    data = _object(row)
    if data is None or entity.fields(data) is None:
        return []
    # TypeORM inserts DEFAULT for omitted columns. save with an id first
    # checks for an existing row, then either inserts or updates a subset.
    inserted = frozenset(v for k, v in entity.columns.items() if k not in entity.generated)
    sites: list[dict[str, Any]] = [dict(verb="insert", columns=Columns(inserted))]
    if op == "save" and entity.primary & data.keys():
        keys = Columns(frozenset(entity.columns[k] for k in entity.primary))
        changed = frozenset(entity.columns[k] for k in data.keys() - entity.primary)
        sites.append(
            dict(
                verb="select",
                columns=Columns(frozenset(entity.columns.values())),
                filters=keys,
                clauses=Clauses(computed=False, derived=False),
            )
        )
        if changed:
            sites.append(dict(verb="update", columns=Columns(optional=changed), filters=keys))
    return sites


def _shapes(entity: _Entity, op: str, call: Any, args: list[Any]) -> list[dict[str, Any]]:
    if entity.incomplete or not entity.columns:
        return []
    if op in _WRITES:
        return _write(entity, op, args)
    if op == "createQueryBuilder":
        chain = _builder(call, args)
        select = _select(entity, *chain) if chain else None
    else:
        select = _find(entity, op, args)
    return [select] if select else []


def _sites(file: _File, models: dict[str, _Entity | None]) -> Iterator[StatementSite]:
    bindings = _bindings(file)
    for call in file.walk():
        receiver, op = _method(call)
        if op not in _METHODS:
            continue
        args = _arg_values(call)
        bound = _receiver(call, receiver, bindings)
        line = call.start_point[0] + 1
        if op == "query":
            yield from _raw_query(file, line, args, bound is not None)
            continue
        if bound is None:
            if op != "createQueryBuilder":
                continue
            bound = ("manager", "")
        kind, name = bound
        if kind == "manager":
            name = _target(args)
            args = args[1:] if args else None
        model = models.get(name)
        if model is None:
            yield StatementSite(file.path, line, "sql", "table", None, None, "open")
            continue
        shapes = _shapes(model, op, call, args) if args is not None else []
        if shapes:
            for shape in shapes:
                yield StatementSite(
                    file.path,
                    line,
                    "sql",
                    "table",
                    model.table,
                    via="model",
                    schema=model.schema,
                    **shape,
                )
            continue
        yield from _open_sites(file.path, line, name, models)


def _raw_query(
    file: _File, line: int, args: list[Any] | None, known: bool
) -> Iterator[StatementSite]:
    if args and args[0].type in {"string", "template_string"}:
        site = _text_site(file, args[0], whole=True)
        if site:
            yield site
    elif known:
        yield StatementSite(file.path, line, "sql", "table", None, None, "open")


def _open_sites(
    path: str, line: int, name: str, models: dict[str, _Entity | None]
) -> Iterator[StatementSite]:
    """Follow unread relation loads once per entity, including cyclic mappings."""
    pending = [name]
    seen = set()
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        related = models.get(current)
        yield StatementSite(
            path,
            line,
            "sql",
            "table",
            related.table if related else None,
            None,
            "open",
            schema=related.schema if related else None,
        )
        if related:
            pending.extend(related.relations)


def _entities(file: _File) -> Iterator[tuple[str, _Entity | None]]:
    for cls in file.walk():
        if cls.type != "class_declaration":
            continue
        owner = cls.parent if cls.parent.type == "export_statement" else cls
        for kind, args in _decorators(owner):
            if kind == "Entity" and cls.child_by_field_name("name") is not None:
                yield file.text(cls.child_by_field_name("name")), _entity(cls, args)


def read_typeorm_sites(
    texts: Mapping[str, str], inputs: dict[str, list[str]] | None = None
) -> list[StatementSite]:
    """Read decorated classes first, then resolve calls across files."""
    code = {p: t for p, t in texts.items() if p.lower().endswith(SUFFIXES)}
    models: dict[str, _Entity | None] = {}
    files = set()
    for path, text in code.items():
        if not ENTITY_RE.search(text):
            continue
        files.add(path)
        for name, model in _entities(_File(path, text)):
            models[name] = None if name in models else model
    if not models:
        return []
    _resolve_foreign_keys(models)
    sites = []
    for path, text in code.items():
        if not PREFILTER_RE.search(text):
            continue
        files.add(path)
        file = _File(path, text)
        sites.extend(_sites(file, models))
    if inputs is not None:
        inputs["files"] = sorted({*inputs.get("files", ()), *files})
        inputs["typeorm"] = ["entities"]
    return sites
