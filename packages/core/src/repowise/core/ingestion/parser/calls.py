"""Call-site extraction: what each call names, on which receiver, from which symbol."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from typing import NamedTuple

from tree_sitter import Node

from ..extractors import node_text
from ..extractors.tcl import is_tcl_package_operand, is_tcl_switch_arm, tcl_call_namespace
from ..lang_helpers import swift
from ..lang_helpers.python import definition_time_scopes, is_local_definition
from ..language_configs import LanguageConfig
from ..models import TS_JS_LANGUAGES, CallReceiver, CallSite, FileInfo, Symbol
from ..parser_helpers import (
    _argument_literal_types,
    _argument_names,
    _count_arguments,
    _cpp_explicit_template_call,
    _elixir_call_is_definitional,
    _find_enclosing_symbol,
    _innermost_by_line,
    _objc_call_is_block_variable,
    _objc_message_selector,
    _overload_arguments,
)
from ..python_tasks import is_fire_and_forget

_node_text = node_text

# ``this.field`` and ``a.b.c``, a path of names the resolver walks field by field.
_JAVA_OWN_FIELD = re.compile(r"(?:this|super)\.([A-Za-z_$][\w$]*)")
_JAVA_FIELD_PATH = re.compile(r"[a-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+")
# ``Outer.Inner``: capitalised names, each after the first holding a lower-case
# letter, so ``X.CONST`` is not one. Same shape as the java.scm member-type pattern.
_JAVA_MEMBER_TYPE_PATH = re.compile(
    r"[A-Z][A-Za-z0-9_]*(?:\.[A-Z][A-Za-z0-9_]*[a-z][A-Za-z0-9_]*)+"
)

def _call_receiver_from_node(node: Node, src: str) -> CallReceiver | None:
    """Describe an inner call captured as another call's receiver.

    The queries identify the complete inner AST node.  This helper reads only
    named tree-sitter fields, so nested arguments and formatting cannot change
    which call is carried into resolution.
    """

    if node.type == "identifier":
        return _dart_call_receiver(node, src)
    if (
        node.type == "call_expression"
        and node.child_by_field_name("function") is None
        and node.child_by_field_name("arguments") is None
    ):
        return _swift_call_receiver(node, src)
    arguments = node.child_by_field_name("arguments")
    argument_count = _count_arguments(arguments) if arguments is not None else None

    target = node.child_by_field_name("name")
    receiver = node.child_by_field_name("object")
    if target is None:
        function = node.child_by_field_name("function")
        if function is None:
            return None
        if function.type == "attribute":
            return _python_attribute_receiver(function, src, argument_count)
        target, receiver = _function_target(function)

    if target is None:
        return None
    target_name = _node_text(target, src).strip()
    if not target_name:
        return None

    receiver_name = None
    if receiver is not None and receiver.type in ("identifier", "this", "self", "scoped_identifier"):
        receiver_name = _node_text(receiver, src).strip() or None
    return CallReceiver(target_name, receiver_name, argument_count)


def _java_chain_receiver(node: Node, inner: CallReceiver, src: str) -> CallReceiver:
    """*inner* with the receiver java.scm captures for the same call outside a chain.

    ``Outer.Inner.m()``, ``new Foo().m()``, ``((Foo) x).m()``, ``this.field.m()``
    and ``a.b.m()``. Either way the call is marked as one on an expression.
    """
    obj = node.child_by_field_name("object")
    if obj is None:
        return inner
    name = None
    if obj.type == "field_access":
        path = "".join(_node_text(obj, src).split())
        own_field = _JAVA_OWN_FIELD.fullmatch(path)
        if own_field:
            name = own_field.group(1)
        elif _JAVA_MEMBER_TYPE_PATH.fullmatch(path) or _JAVA_FIELD_PATH.fullmatch(path):
            name = path
    else:
        name = _java_written_object_type(obj, src)
    return replace(inner, receiver_name=name, unnamed_object=True)


def _java_written_object_type(obj: Node, src: str) -> str | None:
    """The class ``new Foo<T>()``, ``new Outer.Inner()`` or ``((Foo) x)`` writes, as a receiver name."""
    if obj.type == "parenthesized_expression" and obj.named_children:
        obj = obj.named_children[0]
        if obj.type != "cast_expression" or len(obj.children_by_field_name("type")) != 1:
            return None
    elif obj.type != "object_creation_expression":
        return None
    written = obj.child_by_field_name("type")
    if written is not None and written.type == "generic_type":
        written = written.named_children[0]
    if written is None:
        return None
    name = "".join(_node_text(written, src).split())
    if written.type == "type_identifier" or _JAVA_MEMBER_TYPE_PATH.fullmatch(name):
        return name
    return None


def _java_field_owner(site_node: Node, src: str) -> str | None:
    """``System`` of ``System.out.m()``: the type a field access starts at.

    Only a capitalised name holding a lower-case letter, so not a constant.
    """
    obj = site_node.child_by_field_name("object")
    if obj is None or obj.type != "field_access":
        return None
    while obj is not None and obj.type == "field_access":
        obj = obj.child_by_field_name("object")
    if obj is None or obj.type != "identifier":
        return None
    name = _node_text(obj, src)
    if not (name[0].isupper() and any(c.islower() for c in name)):
        return None
    return None if _java_declares(site_node, name, src) else name


def _java_declares(node: Node | None, name: str, src: str) -> bool:
    """Whether an enclosing scope binds *name* to a variable, so it is not a type."""
    if node is None:
        return False
    site = node.start_byte
    while node is not None:
        bound = []
        if node.type == "enhanced_for_statement":
            bound.append(node.child_by_field_name("name"))
        elif node.type == "lambda_expression":
            bound.append(node.child_by_field_name("parameters"))
        for child in node.named_children:
            # A local is only in scope after it is declared; a field anywhere.
            if child.type == "local_variable_declaration" and child.start_byte > site:
                continue
            if child.type in ("local_variable_declaration", "field_declaration"):
                declarators = child.children_by_field_name("declarator")
                bound += [d.child_by_field_name("name") for d in declarators]
            elif child.type in ("formal_parameters", "inferred_parameters"):
                bound += [p.child_by_field_name("name") or p for p in child.named_children]
            elif child.type == "catch_formal_parameter":
                bound.append(child.child_by_field_name("name"))
        if any(b is not None and b.type == "identifier" and _node_text(b, src) == name for b in bound):
            return True
        node = node.parent
    return False


def _swift_call_receiver(call: Node, src: str) -> CallReceiver | None:
    """Describe a Swift call captured as another call's receiver."""
    named = call.named_children
    callee = named[0] if named else None
    suffix = next((child for child in named if child.type == "call_suffix"), None)
    if callee is None or suffix is None:
        return None
    count = _swift_suffix_arg_count(suffix)
    if count is None:
        return None

    if callee.type == "simple_identifier":
        return CallReceiver(_node_text(callee, src).strip(), None, count)
    if callee.type != "navigation_expression" or len(callee.named_children) != 2:
        return None

    receiver, nav_suffix = callee.named_children
    target = next((c for c in nav_suffix.named_children if c.type == "simple_identifier"), None)
    if target is None:
        return None
    receiver_name = _swift_receiver_name(receiver, src)
    if receiver.type != "call_expression" and receiver_name is None:
        return None
    return CallReceiver(_node_text(target, src).strip(), receiver_name, count)


def _swift_suffix_arg_count(suffix: Node) -> int | None:
    """Argument count for a Swift ``call_suffix``, or ``None`` for a ``[...]`` subscript."""
    value_args = next((c for c in suffix.named_children if c.type == "value_arguments"), None)
    if value_args is not None:
        if any(c.type == "[" for c in value_args.children):
            return None
        return _count_arguments(value_args)
    if any(c.type == "lambda_literal" for c in suffix.named_children):
        return 1
    return None


def _swift_receiver_name(receiver: Node, src: str) -> str | None:
    """Receiver text for a Swift inner call, or ``None`` when chained or unsupported."""
    if receiver.type == "call_expression":
        return None
    if receiver.type in ("simple_identifier", "self_expression"):
        return _node_text(receiver, src).strip() or None
    if receiver.type == "navigation_expression":
        return _receiver_text("swift", receiver, src)
    return None


def _function_target(function: Node) -> tuple[Node | None, Node | None]:
    """``(target, receiver)`` named by an inner call's ``function`` field."""
    if function.type in ("identifier", "property_identifier", "field_identifier"):
        return function, None
    if function.type == "generic_name":
        target = function.child_by_field_name("name") or next(
            (child for child in function.named_children if child.type == "identifier"), None
        )
        return target, None
    target = (
        function.child_by_field_name("name")
        or function.child_by_field_name("property")
        or function.child_by_field_name("field")
    )
    receiver = (
        function.child_by_field_name("expression")
        or function.child_by_field_name("object")
        or function.child_by_field_name("argument")
        or function.child_by_field_name("operand")
        or function.child_by_field_name("value")
        or function.child_by_field_name("path")
    )
    return target, receiver


def _python_attribute_receiver(
    function: Node, src: str, argument_count: int | None
) -> CallReceiver | None:
    """Python ``obj.m()``: the receiver is kept as a plain dotted path, and a
    call on anything else is not carried at all.
    """
    target = function.child_by_field_name("attribute")
    obj = function.child_by_field_name("object")
    path = (
        _receiver_text("python", obj, src)
        if obj is not None and obj.type in ("identifier", "attribute")
        else None
    )
    if target is None or path is None:
        return None
    return CallReceiver(_node_text(target, src).strip(), path, argument_count)


def _dart_call_receiver(name: Node, src: str) -> CallReceiver | None:
    """The Dart call whose *name* the query captured: ``a.b(..)``, ``B(..)``.

    A Dart call is a flat selector run with no call node, so the name's
    siblings are read: the selector after it holds the arguments, and the
    node before a ``.b`` selector is its receiver.
    """
    if name.parent.type == "unconditional_assignable_selector":
        head = name.parent.parent
        prev = head.prev_named_sibling
        if prev is not None and any(c.type == "argument_part" for c in prev.named_children):
            receiver = None
        else:
            receiver = _node_text(prev, src).strip() if prev is not None else None
    else:
        head, receiver = name, None
    return CallReceiver(
        _node_text(name, src).strip(), receiver, _dart_argument_count(head.next_named_sibling)
    )


def _dart_argument_count(selector: Node | None) -> int | None:
    """The arguments a Dart ``(selector (argument_part (arguments)))`` passes."""
    parts = selector.named_children if selector is not None else ()
    found = [arg for part in parts for arg in part.named_children if arg.type == "arguments"]
    return _count_arguments(found[0]) if found else None


def _dart_receiver_path(head: Node, target: Node, src: str) -> str | None:
    """The Dart receiver as a plain dotted path: ``r``, or ``r.item`` for ``r.item.m()``.

    A Dart member access is no node of its own: the head is followed by flat
    ``selector`` siblings, and the ones between it and the method's selector
    are the field links. Each must be a plain ``.name``; anything else (a
    call, an index, a ``?.`` hop) drops the site, as it does for TypeScript
    and Python, so it never reaches the bare-call tiers.
    """
    method_selector = target.parent.parent if target.parent is not None else None
    parts = [_node_text(head, src).strip()]
    link = head.next_named_sibling
    while link is not None and link != method_selector:
        accessor = link.named_children[0] if link.named_child_count == 1 else None
        if accessor is None or accessor.type != "unconditional_assignable_selector":
            return None
        names = [c for c in accessor.named_children if c.type == "identifier"]
        if len(names) != 1:
            return None
        parts.append(_node_text(names[0], src).strip())
        link = link.next_named_sibling
    return ".".join(parts) if link is not None else None


# The receiver captures that are themselves a member access, by language (the
# queries widen only these two), and what a plain dotted path of names looks
# like once whitespace is gone.
_PATH_RECEIVERS = frozenset(
    {
        ("typescript", "member_expression"),
        ("javascript", "member_expression"),
        ("python", "attribute"),
        ("apex", "field_access"),
        ("java", "field_access"),
        ("csharp", "member_access_expression"),
        ("swift", "navigation_expression"),
    }
)
_DOTTED_PATH = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+")


def _receiver_text(language: str, node: Node, src: str) -> str | None:
    """The receiver's text, or None to drop the site.

    A dotted receiver (``this.a.b.m()``) is kept only as a plain path of
    names: a call, subscript or optional hop inside it types nothing, and
    dropping the site keeps it off the bare-call tiers.
    """
    if language == "java" and node.type != "super":
        sibling = node.next_named_sibling
        if sibling is not None and sibling.type == "super":
            # ``S.super.m()``: ``S`` qualifies the ``super`` its own pattern captures.
            return None
    text = _node_text(node, src).strip()
    if (language, node.type) not in _PATH_RECEIVERS:
        return text
    path = "".join(text.split())
    return path if _DOTTED_PATH.fullmatch(path) else None


def _objc_call_target(
    site_node: Node, target_node: Node, target_name: str, has_receiver: bool, src: str
) -> str | None:
    """Objective-C call target name, or None to drop the match."""
    # A message send binds one `method:` child per keyword, so
    # `[view setTitle:t forState:s]` matches the query twice. Join the whole
    # selector on the first match and drop the rest.
    if site_node.type == "message_expression":
        return _objc_message_selector(site_node, target_node, src)
    # A block variable invoked with C call syntax (`completionBlock(hit)`) is
    # not a call to a same-named function or property.
    if not has_receiver and _objc_call_is_block_variable(site_node, target_name, src):
        return None
    return target_name


def _jsx_supplied_props(site_node: Node, src: str) -> frozenset[str] | None:
    """Props written on a JSX element, or None when not JSX or a spread hides them."""
    if site_node.type not in ("jsx_self_closing_element", "jsx_opening_element"):
        return None
    props_set: set[str] = set()
    for child in site_node.children:
        if child.type == "jsx_attribute":
            name = next(
                (
                    sub
                    for sub in child.children
                    if sub.type in ("property_identifier", "identifier")
                ),
                None,
            )
            if name is not None:
                props_set.add(_node_text(name, src))
        elif child.type == "jsx_expression" and any(
            sub.type == "spread_element" for sub in child.children
        ):
            return None
    return frozenset(props_set)


def _fold_receiverless_twins(
    calls: list[tuple[tuple[int, int, str], CallSite]],
) -> list[tuple[tuple[int, int, str], CallSite]]:
    """Fold the receiver-less copy of a member call into the copy with a receiver.

    A grammar's bare-call pattern that leaves the object unconstrained (Java's
    ``method_invocation``, Ruby's ``call``) matches ``obj.m()`` too. Resolved on
    its own, that copy binds ``m`` by bare name beside whatever ``obj``'s type
    answers, so it survives only as the member call's ``bare_name_fallback``.
    Keyed on the call node, not the line, so a bare ``m(obj.m())`` keeps its own
    site.
    """
    member_sites = {site for site, call in calls if not _is_bare(call)}
    bare_sites = {site for site, call in calls if site in member_sites and _is_bare(call)}
    folded: list[tuple[tuple[int, int, str], CallSite]] = []
    for site, call in calls:
        if _is_bare(call):
            if site not in member_sites:
                folded.append((site, call))
        elif call.receiver_name and site in bare_sites:
            folded.append((site, replace(call, bare_name_fallback=True)))
        else:
            folded.append((site, call))
    return folded


def _is_bare(call: CallSite) -> bool:
    return not (call.receiver_name or call.receiver_call)


def _dedupe_calls(calls: list[tuple[tuple[int, int, str], CallSite]]) -> list[CallSite]:
    """One call per ``(site, receiver)``, keeping the richest record.

    Two scoped-call patterns can match the same two-part call (one keeps the
    qualifier), so the richer record wins whichever order they arrive in.
    Keyed on the call node, not the line: ``f(a, f(b))`` holds two calls, and
    so does ``.add(x).add(x, y)`` even across lines, since every link of a
    chain reports the chain's first line. Each may bind a different overload.
    """
    deduplicated: dict[tuple[tuple[int, int, str], str | None], CallSite] = {}
    for site, call in calls:
        key = (site, call.receiver_name)
        existing = deduplicated.get(key)
        if existing is None or _richer(call, existing):
            deduplicated[key] = call
    return list(deduplicated.values())


def _richer(call: CallSite, existing: CallSite) -> bool:
    """Does *call* carry something the same-keyed *existing* record lacks?"""
    if existing.receiver_call is None and call.receiver_call is not None:
        return True
    if existing.scope_name is None and call.scope_name is not None:
        return True
    # A bare ``m()`` beside ``a.b.m()`` on its line keeps every tier.
    return existing.on_unnamed_object and not call.on_unnamed_object


def _extract_calls(
    matches: list[dict],
    config: LanguageConfig,
    file_info: FileInfo,
    src: str,
    symbols: list[Symbol],
) -> list[CallSite]:
    """Extract function/method call sites from the AST."""
    from ..language_data import get_builtin_calls

    call_builtins = get_builtin_calls(file_info.language)

    symbol_ranges = sorted(
        # The body of a class in a function runs as part of that function.
        [
            (s.start_line, s.end_line, s.id)
            for s in symbols
            if not is_local_definition(s) or (s.kind != "class" and s.language not in TS_JS_LANGUAGES)
        ],
        key=lambda t: (t[0], -t[1]),
    )
    nested = [
        (s.start_line, s.end_line)
        for s in symbols
        if s.language not in TS_JS_LANGUAGES and is_local_definition(s)
    ]

    # Each call as ``(site, call)``; see ``_fold_receiverless_twins``.
    calls: list[tuple[tuple[int, int, str], CallSite]] = []
    scopes = _Scopes(symbol_ranges, _innermost_by_line(symbol_ranges), nested)
    for capture_dict in matches:
        if "call.site" not in capture_dict:
            continue
        if file_info.language == "swift" and swift.runs_optional_closure(capture_dict["call.site"][0]):
            continue
        found = _call_from_match(
            capture_dict, config, file_info.language, src, call_builtins, scopes
        )
        if found is not None:
            calls.append(found)
    return _dedupe_calls(_fold_receiverless_twins(calls))


class _Scopes(NamedTuple):
    """The symbols of a file by their lines, to find the one a call is made in."""

    ranges: list[tuple[int, int, str]]
    #: The innermost symbol of each line.
    innermost: list[str | None]
    #: The lines of the Python functions and classes inside a function.
    nested: list[tuple[int, int]]

    def caller_of(self, site_node: Node) -> str | None:
        line = site_node.start_point[0] + 1
        if any(start <= line <= end for start, end in self.nested):
            defining = definition_time_scopes(site_node)
            if defining:
                spans = [span for span in self.ranges if span[:2] not in defining]
                return _find_enclosing_symbol(line, spans)
        return self.innermost[line] if line < len(self.innermost) else None


def _call_from_match(
    capture_dict: dict,
    config: LanguageConfig,
    language: str,
    src: str,
    call_builtins: frozenset[str],
    scopes: _Scopes,
) -> tuple[tuple[int, int, str], CallSite] | None:
    """One call match as ``(site key, CallSite)``, or None to drop it."""
    site_nodes = capture_dict.get("call.site", [])
    target_nodes = capture_dict.get("call.target", [])
    if not site_nodes or not target_nodes:
        return None

    site_node = site_nodes[0]
    if language == "tcl" and (is_tcl_switch_arm(site_node) or is_tcl_package_operand(site_node)):
        return None
    names = _call_names(
        capture_dict, site_node, target_nodes[0], config, language, src, call_builtins
    )
    if names is None:
        return None
    target_name, receiver_name = names
    # F#: a dotted static path (``Path.Combine(a, b)``) is one identifier node,
    # so it splits on the text, after the builtin check above.
    if language == "fsharp" and receiver_name is None and "." in target_name:
        receiver_part, _, target_name = target_name.rpartition(".")
        receiver_name = receiver_part.strip()
        target_name = target_name.strip()
        if not target_name:
            return None
    perl_scope = None
    if language == "perl":
        perl_names = _perl_call_names(site_node, target_name, receiver_name)
        if perl_names is None:
            return None
        target_name, receiver_name, perl_scope = perl_names
    qualifier = tcl_namespace = None
    if language == "tcl":
        target_name, qualifier = _split_tcl_command(target_name)
        if not target_name:
            return None
        tcl_namespace = tcl_call_namespace(site_node)

    arg_nodes = capture_dict.get("call.arguments", [])
    receiver_call_nodes = capture_dict.get("call.receiver_call", [])
    receiver_call = (
        _call_receiver_from_node(receiver_call_nodes[0], src) if receiver_call_nodes else None
    )
    if language == "java" and receiver_call is not None and receiver_call.receiver_name is None:
        receiver_call = _java_chain_receiver(receiver_call_nodes[0], receiver_call, src)
    if receiver_call_nodes and receiver_call is None and language == "swift":
        # Avoid resolving an unsupported chained call by its bare name.
        return None
    scope_nodes = capture_dict.get("call.scope", [])
    line = site_node.start_point[0] + 1
    has_object = _OBJECT_TESTS.get(language)
    unnamed = "call.object" in capture_dict or "call.receiver" in capture_dict
    # A Rust chain whose inner call has no name to give (``f()().m()``) has an object too.
    chained = receiver_call is not None if language == "rust" else bool(receiver_call_nodes)
    on_unnamed_object = (
        receiver_name is None
        and not chained
        and (unnamed or (has_object is not None and has_object(site_node)))
    )
    arguments, argument_count = _call_arguments(language, site_node, arg_nodes)
    call = CallSite(
        target_name=target_name,
        receiver_name=receiver_name,
        caller_symbol_id=scopes.caller_of(site_node),
        line=line,
        argument_count=argument_count,
        receiver_call=receiver_call,
        start_byte=target_nodes[0].start_byte,
        argument_types=_written_types(language, site_node, arguments, src),
        argument_names=_argument_names(arguments, src, language) if arguments else None,
        scope_name=(
            _written_scope(scope_nodes[0], language, src) if scope_nodes else (perl_scope or qualifier)
        ),
        namespace=tcl_namespace,
        argument_labels=swift.call_labels(arg_nodes[0].parent) if language == "swift" and arg_nodes else None,
        edge_type=("references" if site_node.type in config.reference_call_node_types else "calls"),
        supplied_props=_jsx_supplied_props(site_node, src),
        # Ceiling: schedulers matched by name, the task followed within its
        # own function only (see ``python_tasks``).
        spawned=language == "python" and is_fire_and_forget(site_node, src),
        program_call=language == "cobol" and site_node.type == "call_statement",
        bare_name_fallback=on_unnamed_object,
        is_construction=site_node.type in config.construction_call_node_types,
        object_type=(
            _java_field_owner(site_node, src) if language == "java" and on_unnamed_object else None
        ),
    )
    return (site_node.start_byte, site_node.end_byte, target_name), call


def _written_scope(scope: Node, language: str, src: str) -> str:
    """The qualifier next to the called name, with ``std::`` kept where a C++ one starts there.

    ``chrono`` alone, of ``std::chrono::duration_cast<T>(d)``, could be a repository's namespace.
    """
    text = _node_text(scope, src).strip()
    outer = scope.parent.parent if language == "cpp" and scope.parent is not None else None
    if outer is None or outer.type != "qualified_identifier":
        return text
    first = outer.child_by_field_name("scope")
    return f"std::{text}" if first is not None and _node_text(first, src).strip() == "std" else text


def _perl_call_names(
    site_node: Node, target_name: str, receiver_name: str | None
) -> tuple[str, str | None, str | None] | None:
    """``(target, receiver, scope)`` of a Perl call; None for the class of ``new Pkg(..)``.

    The grammar nests ``new Pkg(..)``'s ``Pkg(..)`` as a call of its own; the
    query reads the whole as ``Pkg->new``, so the inner one is no call.
    """
    parent = site_node.parent
    if parent is not None and parent.type == "ambiguous_function_call_expression":
        function = parent.child_by_field_name("function")
        if function is not None and function.text == b"new":
            return None
    return _split_perl_call_name(target_name, receiver_name)


def _split_perl_call_name(
    target_name: str, receiver_name: str | None
) -> tuple[str, str | None, str | None] | None:
    """Split Perl's ``Pkg::sub`` form, preserving package scope for plain subs."""
    if "::" not in target_name:
        return target_name, receiver_name, None
    function_form = receiver_name is None
    receiver_name, _, target_name = target_name.rpartition("::")
    if not receiver_name or not target_name:
        return None
    return target_name, receiver_name, receiver_name if function_form else None


def _split_tcl_command(name: str) -> tuple[str, str | None]:
    """``(proc, qualifier)``: ``a::f`` -> ``("f", "a")``, ``::a::f`` -> ``("f", "::a")``, ``::f`` -> ``("f", "::")``."""
    if "::" not in name:
        return name, None
    qualifier, _, leaf = name.rpartition("::")
    return leaf, qualifier or "::"


def _written_types(
    language: str, site_node: Node, arguments: list[Node], src: str
) -> tuple[str | None, ...] | None:
    """The types the arguments show; empty for a C++ call written with template arguments."""
    if arguments:
        return _argument_literal_types(arguments, src, language)
    return () if language == "cpp" and _cpp_explicit_template_call(site_node) else None


def _call_arguments(
    language: str, site_node: Node, arg_nodes: list[Node]
) -> tuple[list[Node], int | None]:
    """A call's argument expressions for overload reading, and how many it passes.

    A C++ call written with template arguments (``f<int>(x)``) names its member
    by them, so its arguments are not read.
    """
    if (
        language == "csharp"
        and not arg_nodes
        and site_node.type == "object_creation_expression"
        and site_node.child_by_field_name("arguments") is None
    ):
        # ``new X { A = 1 }``: an initializer with no argument list runs the
        # parameterless constructor.
        return [], 0
    count = _count_arguments(arg_nodes[0]) if arg_nodes else None
    if language == "cpp" and _cpp_explicit_template_call(site_node):
        return [], count
    return _overload_arguments(language, arg_nodes), count


def _java_object_is_unnamed(site_node: Node) -> bool:
    """Does this Java call have an object, other than a qualified ``this``?

    Asked only of a match with no receiver, so true only on the bare pattern's
    copy. Where a receiver pattern names the object (``a.m()``, ``this.m()``),
    ``_fold_receiverless_twins`` drops this copy and sets ``bare_name_fallback``
    on the named one, which then means a bare-name fallback, not this.
    ``Outer.this.m()`` is an implicit receiver, read as bare.
    """
    if site_node.type != "method_invocation":
        return False
    obj = site_node.child_by_field_name("object")
    if obj is None:
        return False
    field = obj.child_by_field_name("field") if obj.type == "field_access" else None
    return field is None or field.type != "this"


def _csharp_call_has_object(site_node: Node) -> bool:
    """Is this C# call written on an object (``x.M()``, ``x?.M()``), whatever it is?

    As for Java, asked only of a match with no receiver.
    """
    function = site_node.child_by_field_name("function")
    return function is not None and function.type in (
        "member_access_expression",
        "conditional_access_expression",
    )


def _rust_call_has_object(site_node: Node) -> bool:
    """Is this Rust call written on something (``a()?.m()``), whatever it is?

    As for Java, asked only of a match with no receiver. In macro tokens the ``.`` or
    ``::`` before the name says there is an object.
    """
    if site_node.type == "identifier":
        before = site_node.prev_sibling
        return before is not None and before.type in (".", "::")
    function = site_node.child_by_field_name("function")
    if function is not None and function.type == "generic_function":
        function = function.child_by_field_name("function")
    return function is not None and function.type == "field_expression"


#: Whether a call is written on an object, by the languages whose query also matches
#: a call on one it gives no receiver for.
_OBJECT_TESTS: dict[str, Callable[[Node], bool]] = {
    "java": _java_object_is_unnamed,
    "csharp": _csharp_call_has_object,
    "rust": _rust_call_has_object,
    "swift": swift.is_implicit_member,
}


# Words before a name a macro declares, or a type it spells, in its tokens.
_RUST_ITEM_WORDS = frozenset(
    {"fn", "struct", "enum", "trait", "impl", "type", "mod", "static", "const", "union", "dyn"}
)
_RUST_FN_TRAITS = frozenset({"Fn", "FnMut", "FnOnce"})
# Where a Rust token tree holds no code that runs.
_RUST_NON_CODE_TOKEN_TREES = frozenset(
    {"macro_definition", "attribute_item", "inner_attribute_item"}
)


def _rust_token_call(name: Node, target_name: str) -> tuple[str, str | None] | None:
    """``(target, receiver)`` of a call written as tokens in a Rust macro's arguments.

    The name must be followed by a ``(...)`` group, not ``[...]``, ``!`` or
    ``{...}``. Before it, nothing is a bare call, ``a::b::`` a path and
    ``self.`` or ``x.`` a receiver. Any other shape (a chained receiver, a
    turbofish) is a call on an object without a name. Dropped are a macro
    definition's body, a template rather than code that runs, an attribute
    (``#[cfg(all(unix))]``), which calls nothing, and a name the tokens
    declare (``fn foo(``, ``struct S(``) or a closure type (``dyn Fn(i32)``).
    Ceiling: a tuple-struct pattern (``matches!(e, Kind(_))``) reads as a call.
    """
    group = name.next_sibling
    if group is None or group.type != "token_tree" or group.child(0).type != "(":
        return None
    if not _rust_tokens_run(name):
        return None
    before = name.prev_sibling
    if target_name in _RUST_FN_TRAITS or (before is not None and before.type in _RUST_ITEM_WORDS):
        return None
    if before is None or before.type not in (".", "::"):
        return target_name, None
    return target_name, _rust_token_receiver(before)


def _rust_tokens_run(node: Node) -> bool:
    """Whether a token sits in code that runs, outside a macro definition or attribute."""
    parent = node.parent
    while parent is not None:
        if parent.type in _RUST_NON_CODE_TOKEN_TREES or _rust_token_attribute(parent):
            return False
        parent = parent.parent
    return True


def _rust_token_attribute(node: Node) -> bool:
    """Whether *node* is the ``[...]`` of an attribute written as macro tokens.

    Inside a macro's tokens ``#[cfg(all(unix))]`` is a ``#`` (``#!`` for an
    inner one) before a bracket group, never an attribute node.
    """
    if node.type != "token_tree" or node.child(0) is None or node.child(0).type != "[":
        return False
    before = node.prev_sibling
    if before is not None and before.type == "!":
        before = before.prev_sibling
    return before is not None and before.type == "#"


def _rust_token_receiver(joint: Node) -> str | None:
    """The path or variable before a ``::`` or ``.`` *joint* in macro tokens, or None.

    ``a::b::`` gives ``a::b`` and ``x.`` gives ``x``; a chained receiver
    (``a.b().``) or a turbofish (``T::<U>::``) gives None.
    """
    path: list[str] = []
    word = joint.prev_sibling
    while word is not None and word.type in ("identifier", "self", "super", "crate"):
        path.append((word.text or b"").decode())
        link = word.prev_sibling
        if joint.type == "::" and link is not None and link.type == "::":
            word = link.prev_sibling
            continue
        if link is not None and link.type in (".", "::"):
            return None
        break
    return "::".join(reversed(path)) or None


#: The languages whose member calls keep a name that is a builtin's too.
_OWN_METHODS = frozenset({"perl", "python", "typescript", "javascript"})
#: The languages that keep a call on something without a name (``list[0].m()``), which
#: their engine types.
_KEEPS_UNNAMED = frozenset({"typescript", "javascript"})


#: The one-word types of C++, whose names nothing else can have.
_CPP_TYPE_WORDS = frozenset(
    b"bool char char8_t char16_t char32_t wchar_t int float double void".split()
)


def _cpp_built_in_type(argument: Node) -> bool:
    """Is a template's *argument* a type the language itself has, and no value (``int(b)``)?"""
    if argument.type != "type_descriptor":
        return False
    named = argument.child_by_field_name("type")
    around = argument.child_by_field_name("declarator")
    if named is None or (around is not None and around.type == "abstract_function_declarator"):
        return False
    return named.type == "sized_type_specifier" or named.text in _CPP_TYPE_WORDS


def _cpp_reads_as_comparison(target_node: Node) -> bool:
    """Is ``f<..>(x)`` written ``a < b > (c)`` or ``a < b && c > (d)``?

    The grammar has no names to tell the two apart. A template's ``<`` follows its name,
    and nothing is compared with a built-in type (``f <int>(x)``).
    """
    named = target_node.parent
    if named is None or named.type != "template_function":
        return False
    arguments = named.child_by_field_name("arguments")
    if arguments is None:
        return True
    if any(map(_cpp_built_in_type, arguments.named_children)):
        return False
    if arguments.start_byte != target_node.end_byte:
        return True
    return any(
        child.type == "binary_expression"
        and (operator := child.child_by_field_name("operator")) is not None
        and operator.type in ("&&", "||")
        for child in arguments.named_children
    )


def _call_names(
    capture_dict: dict,
    site_node: Node,
    target_node: Node,
    config: LanguageConfig,
    language: str,
    src: str,
    call_builtins: frozenset[str],
) -> tuple[str, str | None] | None:
    """``(target_name, receiver_name)`` as written, or None to drop the site."""
    target_name = config.call_target_name_fn(_node_text(target_node, src).strip(), target_node.type)
    if not target_name:
        return None
    receiver_nodes = capture_dict.get("call.receiver", [])
    if language == "objectivec":
        target_name = _objc_call_target(
            site_node, target_node, target_name, bool(receiver_nodes), src
        )
        if target_name is None:
            return None
    # A method named like a builtin (``$self->open()``, ``loader.all()``) is the
    # receiver's own: only a receiver-less call can mean the builtin. Ceiling:
    # other languages still drop it, until each one's builtin list is checked
    # against its member calls.
    # Rust's builtins are all macros, so only ``name!`` can mean one.
    on_value = receiver_nodes or (
        language in _KEEPS_UNNAMED
        and ("call.object" in capture_dict or "call.receiver_call" in capture_dict)
    )
    if "call.object" in capture_dict and language not in _KEEPS_UNNAMED:
        return None  # the tiers would take it for a bare call
    if (
        target_name in call_builtins
        and not (language in _OWN_METHODS and on_value)
        and not (language == "rust" and site_node.type != "macro_invocation")
        # A header may define its own ``assert`` or ``free``; the resolver asks the includes.
        and not (language in ("c", "cpp") and target_node.parent == site_node)
    ):
        return None
    if language == "cpp" and _cpp_reads_as_comparison(target_node):
        return None
    # Elixir: a definition head (`add(a, b)` in `def add(a, b)`) and a module
    # attribute (`@doc "..."`) are both ``call`` nodes; left in, every function
    # would call itself.
    if language == "elixir" and _elixir_call_is_definitional(site_node, src):
        return None
    if language == "rust" and site_node.type == "identifier":
        return _rust_token_call(site_node, target_name)
    receiver_name = None
    if receiver_nodes:
        receiver_name = (
            _dart_receiver_path(receiver_nodes[0], target_node, src)
            if language == "dart"
            else _receiver_text(language, receiver_nodes[0], src)
        )
        if receiver_name is None and language not in _KEEPS_UNNAMED:
            return None
    return target_name, receiver_name
