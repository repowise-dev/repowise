"""TypeORM 0.3 statement sites from decorated entities and direct calls.

Resolve repository receivers in their lexical scope. A call names its entity's table
and what its method does to it, also when its columns or filters are not read. The
relations it loads with it are named when the options, the entity's own eager mapping or
a builder's joins say which; otherwise each table it may load is an open site.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any

from repowise.core.evidence.statement_join import Clauses, Columns, StatementSite

from .prisma_queries import SUFFIXES, _arg_values, _File, _text_site
from .unread_files import UnreadFiles

ENTITY_RE = re.compile(r"@Entity\s*\(")
PREFILTER_RE = re.compile(
    r"Repository|EntityManager|createQueryBuilder|\bmanager\b|\.\s*query\s*\("
)
#: What a repository method sends. ``save`` and ``remove`` read the row first.
_VERBS: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(
        [
            "find",
            "findBy",
            "findAndCount",
            "findAndCountBy",
            "findOne",
            "findOneBy",
            "findOneOrFail",
            "findOneByOrFail",
            "findOneById",
            "findByIds",
            "count",
            "countBy",
            "exist",
            "exists",
            "existsBy",
            "existBy",
            "preload",
            "sum",
            "average",
            "minimum",
            "maximum",
            "findTrees",
            "findRoots",
            "findDescendants",
            "findAncestors",
        ],
        ("select",),
    ),
    **dict.fromkeys(
        ["update", "increment", "decrement", "softDelete", "softRemove", "restore", "recover"],
        ("update",),
    ),
    "insert": ("insert",),
    "upsert": ("insert",),  # one ``INSERT ... ON CONFLICT``
    "save": ("select", "insert", "update"),
    "delete": ("delete",),
    "remove": ("select", "delete"),
    "clear": ("delete",),
}
#: Reads whose columns and filters :func:`_find` can say.
_FINDS = {"find", "findBy", "findOne", "findOneBy", "count", "countBy"}
_WRITES = {"insert", "update", "delete", "save"}
#: Methods taken on a receiver no type or binding settles; the others are too common.
_KNOWN_ALONE = _WRITES | _FINDS
#: Reads whose first argument is an options object, which can name relations to load.
_OPTION_READS = {"find", "findAndCount", "findOne", "findOneOrFail", "count", "exist", "exists"}
_METHODS = {*_VERBS, "createQueryBuilder", "query"}
_GET_REPOSITORY = {"getRepository", "getTreeRepository"}
#: Methods that take rows, and write what the mapping cascades to.
_ROW_WRITES = {"save", "remove", "softRemove", "recover"}
#: Expressions around a value that do not change it.
_TRANSPARENT = {
    "await_expression",
    "parenthesized_expression",
    "as_expression",
    "non_null_expression",
}
#: What a builder's link says its statement does, and the links that send it.
_BUILDER_VERBS = {
    "insert": "insert",
    "update": "update",
    "softDelete": "update",
    "restore": "update",
    "delete": "delete",
}
_SENDS = frozenset(
    [
        "getOne",
        "getOneOrFail",
        "getMany",
        "getManyAndCount",
        "getRawOne",
        "getRawMany",
        "getRawAndEntities",
        "getCount",
        "getExists",
        "stream",
        "execute",
    ]
)
#: A repository type of the repo's own: an alias, or a class whose ``this`` is one.
_OWN_TYPE_RE = re.compile(
    r"\b(?:type\s+(?P<alias>\w+)\s*=|class\s+(?P<cls>\w+)\s+extends)"
    r"\s*(?:Tree)?Repository\s*<\s*(?P<entity>\w+)\s*>"
)
_DECLARED_RE = re.compile(r"\b(?:type|class|interface)\s+(\w+)\s*(?=[={<]|extends\b|implements\b)")
#: The options ``@Entity`` has in TypeORM. Another ORM's decorator names its table by its own.
_ENTITY_OPTIONS = {"name", "schema", "database", "orderBy", "engine", "synchronize", "comment"} | {
    "withoutRowid"
}
_JOIN_RE = re.compile(r"(?:left|inner)Join")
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


@dataclass(frozen=True)
class _Relation:
    target: str
    #: Loaded with every find of the entity holding it.
    eager: bool
    #: Loaded where the property is read, or the options do not say when.
    lazy: bool
    cascade: bool


@dataclass(frozen=True)
class _Load:
    """An entity a statement reads beside its own."""

    entity: str
    #: Loaded by a find, with the relations its mapping loads eagerly. Otherwise joined.
    eager: bool = True


@dataclass
class _Entity:
    table: str
    schema: str | None
    columns: dict[str, str] = field(default_factory=dict)
    generated: set[str] = field(default_factory=set)
    primary: set[str] = field(default_factory=set)
    relations: dict[str, _Relation] = field(default_factory=dict)
    foreign_keys: dict[str, str] = field(default_factory=dict)
    incomplete: bool = False

    def fields(self, obj: dict[str, Any] | None) -> frozenset[str] | None:
        if obj is None or not self.columns.keys() >= obj.keys():
            return None
        return frozenset(self.columns[key] for key in obj)


def _entity(cls: Any, args: list[Any]) -> _Entity | None:
    cls_name = cls.child_by_field_name("name")
    named = _entity_names(args)
    if cls_name is None or named is None:
        return None
    # Loads every table dialect, which a repo without an entity never needs.
    from .extractors.data.typeorm import _default_table

    table, schema = named
    entity = _Entity(
        (table or _default_table(cls_name.text.decode())).lower(),
        schema.lower() if schema else None,
    )
    for member in cls.child_by_field_name("body").named_children:
        for kind, params in _decorators(member):
            _column(entity, member, kind, params)
    entity.incomplete |= any(c.type == "class_heritage" for c in cls.named_children)
    return entity


def _entity_names(args: list[Any]) -> tuple[str | None, str | None] | None:
    """The table and schema ``@Entity`` gives, None when its options are not read."""
    table = _string(args[0]) if args else None
    options = args[1:] if table else args
    opts = _object(options[0]) if options else {}
    if opts is None or opts.keys() - _ENTITY_OPTIONS:
        return None
    said = {key: _string(opts[key]) for key in ("name", "schema") if key in opts}
    if not all(said.values()):
        return None
    return said.get("name") or table, said.get("schema")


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


def _related_entity(args: list[Any]) -> str:
    """The entity of ``@ManyToOne(() => User)`` or ``@ManyToOne('User')``."""
    if not args:
        return "?"
    target = args[0].child_by_field_name("body")
    return _string(args[0]) or (target.text.decode() if target is not None else "?")


def _mapping(member: Any, args: list[Any]) -> _Relation:
    options = [_object(arg) for arg in args if arg.type == "object"]
    unread = None in options
    said = {key: value for opts in options if opts for key, value in opts.items()}
    typed = member.child_by_field_name("type")
    return _Relation(
        _related_entity(args),
        eager="eager" in said and said["eager"].type == "true",
        lazy=unread or "lazy" in said or (typed is not None and b"Promise" in typed.text),
        cascade=unread or "cascade" in said,
    )


def _relation(entity: _Entity, member: Any, kind: str, args: list[Any]) -> None:
    prop = member.child_by_field_name("name")
    relation = _mapping(member, args)
    entity.relations[prop.text.decode() if prop is not None else "?"] = relation
    entity.incomplete |= kind not in {"ManyToOne", "OneToMany"} or any(
        arg.type == "object" for arg in args
    )
    if kind == "ManyToOne":
        if prop is None or prop.type != "property_identifier":
            entity.incomplete = True
            return
        entity.foreign_keys[prop.text.decode()] = relation.target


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


def _repository(call: Any) -> str | None:
    """The entity of ``getRepository(X)``, on a data source or imported on its own."""
    fn = call.child_by_field_name("function") if call.type == "call_expression" else None
    if fn is None:
        return None
    name = fn.text.decode() if fn.type == "identifier" else _method(call)[1]
    return _target(_arg_values(call)) if name in _GET_REPOSITORY else None


def _scopes(node: Any) -> Iterator[Any]:
    parent = node.parent
    while parent is not None:
        if parent.type in _SCOPES:
            yield parent
        parent = parent.parent


def _target(args: list[Any] | None) -> str:
    return args[0].text.decode() if args and args[0].type == "identifier" else "?"


#: How many choices inside one another a value is read through.
_MAX_CHOICES = 8


def _held(value: Any, depth: int = 0) -> tuple[str, str] | None:
    """What *value* is: ``repo`` of an entity, ``manager``, or ``row`` of an entity."""
    while value.type in _TRANSPARENT and value.named_children:
        value = value.named_children[0]
    if (entity := _repository(value)) is not None:
        return "repo", entity
    if value.type == "member_expression" and value.text.endswith(b".manager"):
        return "manager", ""
    if value.type in {"binary_expression", "ternary_expression"}:
        return _chosen(value, depth) if depth < _MAX_CHOICES else None
    entity = _made(value)
    return ("row", entity) if entity else None


def _chosen(value: Any, depth: int) -> tuple[str, str] | None:
    """What every branch of a choice is, None when they differ or one may be another entity."""
    names = ("left", "right", "consequence", "alternative")
    if (operator := value.child_by_field_name("operator")) is not None and operator.type == "&&":
        names = ("right",)  # the left side is what the choice is when it is falsy
    sides = [side for name in names if (side := value.child_by_field_name(name)) is not None]
    held = {_held(side, depth + 1) for side in sides if side.type not in {"null", "undefined"}}
    if ("manager", "") in held:
        held.discard(None)  # ``given ?? this.manager``: a manager is not of one entity
    elif any(side.type == "this" for side in sides):
        held.discard(None)  # in a repository class, whose entity the other branch names
    return held.pop() if len(held) == 1 else None


def _made(value: Any) -> str | None:
    """The entity of ``new X()``, or of what a manager makes or finds for ``X``."""
    if value.type == "new_expression":
        cls = value.child_by_field_name("constructor")
        return cls.text.decode() if cls.type == "identifier" else None
    op = _method(value)[1]
    if op != "create" and not op.startswith("find"):
        return None
    entity = _target(_arg_values(value))
    return None if entity == "?" else entity


def _binding(node: Any, types: Mapping[str, str]) -> tuple[str, str] | None:
    value = node.child_by_field_name("value")
    if value is not None and (held := _held(value)) is not None:
        return held
    for kind, args in _decorators(node):
        if kind == "InjectRepository":
            return "repo", _target(args)
    annotation = node.child_by_field_name("type")
    if annotation is not None:
        text = annotation.text.decode()
        if text.strip(": ") == "EntityManager":
            return "manager", ""
        match = re.fullmatch(r":\s*(?:Tree)?Repository\s*<\s*(\w+)\s*>", text)
        entity = match[1] if match else types.get(text.strip(": "))
        if entity:
            return "repo", entity
    elif node.type in _PARAMETERS and node.text.lower().endswith(b"manager"):
        return "manager", ""  # ``transaction(async (manager) => ...)``
    return None


def _own_types(texts: Iterable[str], code: Iterable[str]) -> dict[str, str]:
    """``{type: entity}`` of the repository types *texts* name. ``"?"`` when two differ, or
    when one of *code*, all files of the repo, gives the name to something else."""
    types: dict[str, str] = {}
    own: Counter[str] = Counter()
    for text in texts:
        for match in _OWN_TYPE_RE.finditer(text):
            name, entity = match["alias"] or match["cls"], match["entity"]
            types[name] = entity if types.get(name, entity) == entity else "?"
            own[name] += 1
    if types:
        declared = Counter(name for text in code for name in _DECLARED_RE.findall(text))
        types.update((name, "?") for name in types if declared[name] > own[name])
    return types


def _bindings(
    file: _File, types: Mapping[str, str]
) -> dict[tuple[Any, str], tuple[str, str] | None]:
    bindings: dict[tuple[Any, str], tuple[str, str] | None] = {}
    for node in file.walk():
        for scope, name in _shadows(node):
            key = file.text(name)
            bindings[scope, key] = ("manager", "") if key.lower().endswith("manager") else None
        if node.type == "class_declaration":
            own = _OWN_TYPE_RE.search(file.text(node).partition("{")[0])
            if own is not None:
                bindings[node.child_by_field_name("body"), "this"] = ("repo", own["entity"])
            continue
        if node.type not in {"variable_declarator", "public_field_definition"} | _PARAMETERS:
            continue
        name = node.child_by_field_name("name") or node.child_by_field_name("pattern")
        if name is None or name.type in _PATTERNS:
            continue
        key = file.text(name)
        scope = next(_scopes(node), None)
        bound = _binding(node, types)
        if node.type != "public_field_definition":
            bindings[scope, key] = bound
        if node.type == "public_field_definition" or any(
            c.type == "accessibility_modifier" for c in node.named_children
        ):
            owner = next((s for s in _scopes(node) if s.type == "class_body"), None)
            bindings[owner, "this." + key] = bound
    _invalidate_reassignments(file, bindings)
    return bindings


_PARAMETERS = {"required_parameter", "optional_parameter"}
_PATTERNS = {"object_pattern", "array_pattern"}


def _shadows(node: Any) -> Iterator[tuple[Any, Any]]:
    """``(scope, name)`` of the names *node* declares without saying what they hold."""
    if node.type == "arrow_function":
        if (only := node.child_by_field_name("parameter")) is not None:
            yield node, only
    elif node.type == "for_in_statement":
        body, left = node.child_by_field_name("body"), node.child_by_field_name("left")
        if left is not None:
            scope = body if body.type == "statement_block" else next(_scopes(node), None)
            yield from ((scope, name) for name in _pattern_names(left))
    elif node.type == "catch_clause":
        if (caught := node.child_by_field_name("parameter")) is not None:
            yield from ((node.child_by_field_name("body"), n) for n in _pattern_names(caught))
    elif node.type in {"variable_declarator"} | _PARAMETERS:
        name = node.child_by_field_name("name") or node.child_by_field_name("pattern")
        if name is not None and name.type in _PATTERNS:
            yield from ((next(_scopes(node), None), n) for n in _pattern_names(name))


def _pattern_names(pattern: Any) -> list[Any]:
    """The names a target binds: ``x``, ``[a, b]`` or ``{a, b: c}``."""
    names, pending = [], [pattern]
    while pending:
        node = pending.pop()
        if node.type in {"identifier", "shorthand_property_identifier_pattern"}:
            names.append(node)
        elif node.type in _PATTERNS | {"rest_pattern"}:
            pending.extend(node.named_children)
        elif node.type in {"assignment_pattern", "object_assignment_pattern"}:
            pending.append(node.child_by_field_name("left"))  # not the default value
        elif node.type == "pair_pattern":
            pending.append(node.child_by_field_name("value"))
    return names


def _invalidate_reassignments(file: _File, bindings: dict) -> None:
    """A reassignment can change the table even for calls in a nested closure."""
    for node in file.walk():
        if node.type != "assignment_expression":
            continue
        left = node.child_by_field_name("left")
        if left is None:
            continue
        for target in [left] if left.type == "member_expression" else _pattern_names(left):
            _invalidate(node, file.text(target), bindings)


def _invalidate(node: Any, key: str, bindings: dict) -> None:
    for scope in _scopes(node):
        if (scope, key) in bindings:
            if (was := bindings[scope, key]) is not None:
                bindings[scope, key] = ("repo", "?") if was[0] != "row" else None
            return


def _receiver(call: Any, receiver: Any, bindings: dict) -> tuple[str, str] | None:
    if (entity := _repository(receiver)) is not None:
        return "repo", entity
    name = receiver.text.decode()
    for scope in _scopes(call):
        if (scope, name) in bindings:
            bound = bindings[scope, name]
            return bound if bound is None or bound[0] != "row" else None
    if name == "manager" or name.endswith(".manager"):
        return "manager", ""
    if name.endswith("Repository"):
        return "repo", "?"
    return None


def _row(call: Any, arg: Any, bindings: dict) -> str | None:
    """The entity *arg* is a row or a list of rows of, None when that is not read."""
    if arg.type == "identifier":
        for scope in _scopes(call):
            if (bound := bindings.get((scope, arg.text.decode()), "")) != "":
                return bound[1] if bound and bound[0] == "row" else None
        return None
    return _made(arg)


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


def _child(node: Any, field_name: str) -> Any:
    """*node*'s child of that field, None when either is missing."""
    return node.child_by_field_name(field_name) if node is not None else None


#: A method of a chain and its arguments, None when they are not all read.
_Link = tuple[str, "list[Any] | None"]


@dataclass
class _Calls:
    """What the names of one file hold, and the calls made on each."""

    file: _File
    bindings: dict[tuple[Any, str], tuple[str, str] | None]
    _made: dict[Any, dict[bytes, list[Any]]] = field(default_factory=dict)
    _on: dict[tuple[Any, bytes], list[_Link]] = field(default_factory=dict)

    @cached_property
    def _next(self) -> dict[int, Any]:
        """The call made on each call's result, by id: asking for a parent walks the tree."""
        chained = {}
        for node in self.file.walk():
            receiver = _method(node)[0]
            if receiver is not None and receiver.type == "call_expression":
                chained[receiver.id] = node
        return chained

    def links(self, call: Any) -> tuple[list[_Link], Any]:
        """The methods called on *call*'s result, in order, and the outermost call."""
        links = []
        while (outer := self._next.get(call.id)) is not None:
            links.append((_method(outer)[1], _arg_values(outer)))
            call = outer
        return links, call

    def on(self, scope: Any, name: Any) -> list[_Link]:
        """The methods called on the variable *name* of *scope*, in order."""
        key = (scope, name.text)
        if key not in self._on:
            links = self._on[key] = []
            for node in self._calls_on(scope, name):
                links.append((_method(node)[1], _arg_values(node)))
                links.extend(self.links(node)[0])
        return self._on[key]

    def _calls_on(self, scope: Any, name: Any) -> list[Any]:
        if scope not in self._made:
            made = self._made[scope] = {}
            pending = [scope]
            while pending:
                node = pending.pop()
                pending.extend(reversed(node.named_children))
                receiver = _method(node)[0] if node.type == "call_expression" else None
                if receiver is not None and receiver.type == "identifier":
                    made.setdefault(receiver.text, []).append(node)
        return [c for c in self._made[scope].get(name.text, ()) if self._scope(c, name) == scope]

    def _scope(self, call: Any, name: Any) -> Any:
        """The scope that declares the *name* a call is made on."""
        key = name.text.decode()
        return next((s for s in _scopes(call) if (s, key) in self.bindings), None)


def _builder_links(call: Any, calls: _Calls) -> list[_Link]:
    """Every method the builder made at *call* gets, also through the variable holding it."""
    links, outermost = calls.links(call)
    if any(op in _SENDS for op, _ in links):
        return links  # a variable holds the rows, not the builder
    holder = outermost.parent
    while holder.type in _TRANSPARENT:
        holder = holder.parent
    name = _child(holder, "name") if holder.type == "variable_declarator" else None
    if name is None or name.type != "identifier":
        return links
    return links + calls.on(next(_scopes(holder), None), name)


def _builder_target(links: list[_Link], models: Mapping[str, Any]) -> str:
    """The entity a builder's links point it at: ``into(X)``, ``from(X)``, ``update(X)``.
    ``""`` when none does, ``"?"`` when the entity is not read."""
    for op, params in links:
        if op not in {"into", "from", "update"} or not params:
            continue
        name = _target(params[:1])
        if name in models or op != "update":
            return name
        if any(other == "set" for other, _ in links):
            return "?"  # ``update(entity).set(values)``, not ``update(values)``
    return ""


def _builder_reads(
    entity: _Entity, links: list[_Link], args: list[Any] | None
) -> tuple[str | None, list[_Load] | None]:
    """A builder's verb (None when nothing seen sends it) and the entities it joins,
    None when one of its joins is not read."""
    verb = next((_BUILDER_VERBS[op] for op, _ in links if op in _BUILDER_VERBS), None)
    if verb is None and any(op in _SENDS for op, _ in links):
        verb = "select"
    alias = _string(args[0]) if args else None
    joined = [_joined(entity, alias, *link) for link in links if _JOIN_RE.match(link[0])]
    read = [_Load(name, eager=False) for name in joined if name is not None]
    return verb, read if len(read) == len(joined) else None


def _joined(entity: _Entity, alias: str | None, op: str, params: list[Any] | None) -> str | None:
    """The entity a join of the builder *alias* names, None when it is not read."""
    # ``leftJoinAndMapOne('u.photo', Photo, ...)`` names the property to fill first.
    at = 1 if "Map" in op else 0
    head = params[at] if params and len(params) > at else None
    if head is not None and head.type == "identifier":
        return head.text.decode()
    owner, _, prop = (_string(head) or "").partition(".")
    return entity.relations[prop].target if prop in entity.relations and owner == alias else None


def _asked(entity: _Entity, options: Any) -> list[_Load] | None:
    """The entities a find's *options* load beside its own; None when they do not say."""
    opts = _object(options)
    if opts is None:
        return None
    where = _object(opts["where"]) if "where" in opts else {}
    if where is None:
        return None if entity.relations else []
    # A relation a filter names is joined, and one that ``relations`` names is loaded.
    # An operator (``author: IsNull()``) compares the key the entity has itself.
    props = {
        prop: False
        for prop, value in where.items()
        if prop in entity.relations and value.type != "call_expression"
    }
    if (relations := opts.get("relations")) is not None:
        if relations.type == "array":
            names = [_string(item) for item in relations.named_children]
        else:
            tree = _object(relations)
            if tree is None or any(value.type != "true" for value in tree.values()):
                return None
            names = list(tree)
        if not all(name in entity.relations for name in names):
            return None  # a computed name, or a path into a relation's own relations
        props.update(dict.fromkeys((name for name in names if name), True))
    return [_Load(entity.relations[prop].target, eager) for prop, eager in sorted(props.items())]


def _related(entity: _Entity, op: str, args: list[Any] | None) -> list[_Load] | None:
    """The other entities a repository call reads, None when it does not say which."""
    if args is None:
        return None
    if op in _ROW_WRITES:
        return None if any(r.cascade for r in entity.relations.values()) else []
    if _VERBS[op] != ("select",):
        return []
    if any(relation.lazy for relation in entity.relations.values()):
        return None
    if args and b"loadEagerRelations" in args[0].text:
        return None
    asked = _asked(entity, args[0]) if args and op in _OPTION_READS else []
    if asked is None:
        return None
    if not op.startswith("find") or op == "findByIds":  # which loads none in 0.3
        return [_Load(load.entity, eager=False) for load in asked]
    return [*asked, *(_Load(r.target) for r in entity.relations.values() if r.eager)]


def _shapes(entity: _Entity, op: str, call: Any, args: list[Any]) -> list[dict[str, Any]]:
    if entity.incomplete or not entity.columns:
        return []
    if op in _WRITES:
        return _write(entity, op, args)
    op = op.removesuffix("OrFail")
    if op == "createQueryBuilder":
        chain = _builder(call, args)
        select = _select(entity, *chain) if chain else None
    else:
        select = _find(entity, op, args) if op in _FINDS else None
    return [select] if select else []


def _sites(
    file: _File, models: dict[str, _Entity | None], types: Mapping[str, str]
) -> Iterator[StatementSite]:
    bindings = _bindings(file, types)
    calls = _Calls(file, bindings)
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
            name, args = _managed(call, op, args, bindings)
        links = _builder_links(call, calls) if op == "createQueryBuilder" else []
        name = _builder_target(links, models) or name
        if models.get(name) is not None:
            yield from _entity_sites(file.path, call, op, args, name, models, links)
        elif op in _KNOWN_ALONE or op == "createQueryBuilder" or kind == "repo":
            yield StatementSite(file.path, line, "sql", "table", None, None, "open")


def _managed(
    call: Any,
    op: str,
    args: list[Any] | None,
    bindings: dict[tuple[Any, str], tuple[str, str] | None],
) -> tuple[str, list[Any] | None]:
    """The entity a manager's method is given, and its arguments as a repository takes them."""
    if op in _ROW_WRITES and args and (entity := _row(call, args[0], bindings)):
        return entity, args  # ``manager.save(user)`` names no entity itself
    return _target(args), args[1:] if args else None


def _entity_sites(
    path: str,
    call: Any,
    op: str,
    args: list[Any] | None,
    name: str,
    models: dict[str, _Entity | None],
    links: list[_Link],
) -> Iterator[StatementSite]:
    """The sites of the repository method *op* on the entity *name*, a known one."""
    entity = models[name]
    assert entity is not None
    line = call.start_point[0] + 1
    shapes = _shapes(entity, op, call, args) if args is not None else []
    for shape in shapes:
        yield _model_site(path, line, entity, **shape)
    if not shapes:
        yield from _unread_sites(path, line, name, models, _unread(entity, op, links, args))


def _unread(
    entity: _Entity,
    op: str,
    links: list[_Link],
    args: list[Any] | None,
) -> tuple[tuple[str, ...], list[_Load] | None]:
    """The verbs of a call whose shape is not read, and the other entities it reads."""
    if op != "createQueryBuilder":
        return _VERBS[op], _related(entity, op, args)
    verb, joined = _builder_reads(entity, links, args)
    return ((verb,) if verb else ()), joined


def _model_site(path: str, line: int, entity: _Entity, **shape: Any) -> StatementSite:
    return StatementSite(
        path, line, "sql", "table", entity.table, via="model", schema=entity.schema, **shape
    )


def _call_site(path: str, line: int, entity: _Entity, verb: str | None) -> StatementSite:
    """A site that names a table and what is done to it, and no more of its statement."""
    via = "call" if verb else "open"
    return replace(_model_site(path, line, entity, verb=verb), via=via)


def _with_eager(
    name: str, related: list[_Load], models: dict[str, _Entity | None]
) -> list[_Entity] | None:
    """The entities of *related* and what each loads eagerly, without *name*'s own;
    None when one of them is not read."""
    loaded: dict[str, _Entity] = {}
    pending = list(related)
    followed: set[str] = set()
    while pending:
        load = pending.pop(0)
        model = models.get(load.entity)
        if model is None:
            return None
        if load.entity != name:
            loaded[load.entity] = model
        if load.eager and load.entity not in followed | {name}:
            followed.add(load.entity)
            pending.extend(_Load(r.target) for r in model.relations.values() if r.eager)
    return list(loaded.values())


def _unread_sites(
    path: str,
    line: int,
    name: str,
    models: dict[str, _Entity | None],
    says: tuple[tuple[str, ...], list[_Load] | None],
) -> Iterator[StatementSite]:
    """The sites of a call on *name*'s table for what :func:`_unread` *says* of it."""
    verbs, related = says
    entity = models[name]
    assert entity is not None
    for verb in verbs:
        yield _call_site(path, line, entity, verb)
    loaded = _with_eager(name, related, models) if related is not None else None
    if loaded is None:
        yield from _open_sites(path, line, name, models)
        return
    if not verbs:  # a builder sent elsewhere, on this table whatever is added to it
        yield _call_site(path, line, entity, None)
    for model in loaded:
        yield _call_site(path, line, model, "select")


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
            pending.extend(relation.target for relation in related.relations.values())


def _entities(file: _File) -> Iterator[tuple[str, _Entity | None]]:
    for cls in file.walk():
        if cls.type != "class_declaration":
            continue
        owner = cls.parent if cls.parent.type == "export_statement" else cls
        for kind, args in _decorators(owner):
            if kind == "Entity" and cls.child_by_field_name("name") is not None:
                yield file.text(cls.child_by_field_name("name")), _entity(cls, args)


def read_typeorm_sites(
    texts: Mapping[str, str], inputs: dict[str, list[str]] | None, unread: UnreadFiles
) -> list[StatementSite]:
    """Read decorated classes first, then resolve calls across files.
    The files of *unread* are left out."""
    code = {p: t for p, t in texts.items() if p.lower().endswith(SUFFIXES)}
    models: dict[str, _Entity | None] = {}
    files = set()
    for path, text in code.items():
        if not ENTITY_RE.search(text) or "@mikro-orm/" in text:
            continue
        if path in unread:
            continue
        files.add(path)
        with unread.reading(path):
            for name, model in _entities(_File(path, text)):
                models[name] = None if name in models else model
    if not models:
        return []
    for text in (code.get(path, "") for path in unread):
        if ENTITY_RE.search(text):  # it may map a class of the same name
            models.update((n, None) for n in _DECLARED_RE.findall(text) if n in models)
    _resolve_foreign_keys(models)
    calling = {path: text for path, text in code.items() if PREFILTER_RE.search(text)}
    types = _own_types(calling.values(), code.values())
    sites: list[StatementSite] = []
    for path, text in calling.items():
        if path in unread:
            continue
        files.add(path)
        with unread.reading(path):
            sites.extend(_sites(_File(path, text), models, types))
    if inputs is not None:
        inputs["files"] = sorted({*inputs.get("files", ()), *files})
        inputs["typeorm"] = ["entities"]
    return sites
