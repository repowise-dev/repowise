"""The CCN / cognitive / max-nesting engine.

``_walk_function_body`` is the recursive per-function walk: it accumulates
McCabe cyclomatic complexity, cognitive complexity, max nesting
depth, ``bumps`` (independent heavy branches), and a side-channel of compound
boolean conditions. The helpers above it classify branch / loop / case / catch
nodes and pull condition subtrees out for the boolean-operator tally.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from .ast_utils import is_extra_function_unit, is_named_lambda
from .body_facts import BodyTally, step
from .elixir import condition_nodes, is_catch_all_condition, is_cond
from .languages import (
    LanguageNodeMap,
    call_control_texts,
    call_role,
    call_target_text,
    is_call_branch,
    is_call_loop,
    is_call_switch,
    is_function_def,
)
from .models import ConditionComplexity

if TYPE_CHECKING:
    from tree_sitter import Node


def _is_boolean_operator(node: Node, lmap: LanguageNodeMap) -> bool:
    """True if this node represents a logical ``&&`` / ``||`` operator."""
    if not _is_operator_token(node, lmap):
        return False
    return lmap.logical_operator is None or bool(lmap.logical_operator(node))


def _is_operator_token(node: Node, lmap: LanguageNodeMap) -> bool:
    """True if this node carries an ``&&`` / ``||`` / ``and`` / ``or`` operator."""
    if node.type in lmap.boolean_operator_kinds:
        return True
    if node.type in lmap.boolean_operator_text_kinds:
        # The operator child carries the literal token text.
        for child in node.children:
            if child.text is None:
                continue
            tok = child.text
            if tok in (b"&&", b"||", b"and", b"or"):
                return True
    return (
        node.type in ("&&", "||")
        and node.parent is not None
        and node.parent.type == "let_chain"
    )


_BODY_FIELD_NAMES = (
    "body",
    "consequence",
    "alternative",
    "else_clause",
    "block",
)

# The ``if``-shaped node types that can appear as an ``else if`` / ``elif``
# chain continuation. Ternaries / ``if_element`` collection-``if`` are
# deliberately excluded — only statement-level if chains flatten. Pascal's
# ``if`` (bare then, no else) and ``ifElse`` (then/else) are two distinct
# node types for the same construct -- either can be a chain's last arm
# (bare ``if`` when it has no further ``else``, ``ifElse`` when it does).
_ELSE_IF_NODE_KINDS = frozenset(
    {
        "if_statement",
        "if_expression",
        "elif_clause",
        "elif_expression",
        "elsif",
        "else_if_clause",
        "if_let_expression",
        "if",
        "ifElse",
    }
)

# Token spelling(s) an else-if continuation's previous sibling carries when
# the grammar has no dedicated wrapper node for it (Java / Go / C# / Dart /
# Kotlin spell it "else"; Pascal spells it "kElse").
_ELSE_TOKEN_KINDS = frozenset({"else", "kElse"})

# C / C++ conditional-compilation blocks. Their arms (``#if`` / ``#elif`` /
# ``#else``) are alternative builds of the same code, not code that all runs, so
# the walker keeps only the largest arm's CCN and cognitive complexity.
_PREPROC_CONDITIONAL_KINDS = frozenset({"preproc_if", "preproc_ifdef"})

# Branch nodes that are a decision point (count toward CCN) but do NOT open a
# nesting level: a comprehension filter (``[x for x in xs if a]``) and a match
# ``case ... if guard:`` both parse as ``if_clause`` and sit inline, not as a
# nested block; Scala's ``guard`` (for-comprehension filter / match-case guard)
# is the same inline shape, and Ruby's one-line modifier forms (``return x if
# cond`` / ``x += 1 until done`` / ``x rescue nil``) are too. Treating them as
# flat keeps ``max_nesting`` / ``cognitive`` honest — they were only added to
# ``branch_kinds`` / ``loop_kinds`` / ``catch_kinds`` for the CCN count.
_FLAT_BRANCH_KINDS = frozenset(
    {
        "if_clause",
        "guard",
        # Swift ``for x in xs where c`` / ``catch E where c``.
        "where_clause",
        # Swift ``guard c else { return }``: an early exit, the code after it
        # stays at the same level.
        "guard_statement",
        "if_modifier",
        "unless_modifier",
        "while_modifier",
        "until_modifier",
        "rescue_modifier",
        # Perl's statement modifiers (``return if $x`` / ``$i++ while $c``).
        "postfix_conditional_expression",
        "postfix_for_expression",
        "postfix_loop_expression",
    }
)

# Perl's ``if`` / ``unless`` node names say "conditional" but are not ternaries.
_CONDITIONAL_STATEMENT_KINDS = frozenset(
    {"conditional_statement", "postfix_conditional_expression"}
)


def _is_elif_continuation(node: Node) -> bool:
    """True when *node* is an ``else if`` / ``elif`` chain continuation.

    Such an arm is visually flat guard-clause dispatch but the grammar nests
    each arm under the previous ``else`` / ``alternative`` slot. We recognise
    the continuation so the walker charges it a branch point (CCN) without
    opening a fresh nesting level — mirroring the flat-``switch``/``match``
    special-case. The AST shape differs per grammar:

    - Python: a dedicated ``elif_clause`` node (always a continuation).
    - F#: a dedicated ``elif_expression`` node (always a continuation).
    - Ruby: a dedicated ``elsif`` node (always a continuation).
    - PHP: a dedicated ``else_if_clause`` node for ``elseif`` (always a
      continuation); ``else if`` is wrapped in an ``else_clause`` as below.
    - TypeScript / Rust / C++: the else-if is wrapped in an ``else_clause``.
    - Java / Go / C# / Dart / Kotlin / Pascal: the else-if node is the
      sibling that immediately follows the parent ``if``'s else token
      (spelled ``else`` in those grammars, ``kElse`` in Pascal's).
    """
    if node.type == "elseif":
        # Tcl's named ``elseif`` arm; PHP's ``elseif`` is an unnamed keyword token.
        return node.is_named
    if node.type not in _ELSE_IF_NODE_KINDS:
        return False
    if node.type in ("elif_clause", "elif_expression", "elsif", "else_if_clause"):
        return True
    parent = node.parent
    if parent is None:
        return False
    if parent.type == "else_clause":
        return True
    prev = node.prev_sibling
    return prev is not None and prev.type in _ELSE_TOKEN_KINDS


def is_markup(node: Node) -> bool:
    """True for a JSX node: an element, attribute, expression slot or text."""
    return node.type.startswith("jsx_")


# Nodes inside JSX whose contents are values, not rendered choices:
# ``{fmt(a ? b : c)}`` and ``style={{k: a ? b : c}}``.
_MARKUP_VALUE_KINDS = frozenset({"arguments", "object"})


def _unparen(node: Node | None) -> Node | None:
    while node is not None and node.type == "parenthesized_expression" and node.named_children:
        node = node.named_children[0]
    return node


def _ternary_else_arm(node: Node, lmap: LanguageNodeMap) -> Node | None:
    """The else-arm of a ternary: its ``alternative`` where the grammar names
    it, else its last named child.

    A positional grammar (``ternary_arms_positional``) spells the arms as the
    node's first and last named children instead of ``consequence`` /
    ``alternative`` fields — Python's ``X if C else Y`` orders them
    ``X``, ``C``, ``Y``. Locating the else-arm by position lets a chain arm be
    recognised as flat for those languages too.
    """
    arm = node.child_by_field_name("alternative")
    if arm is not None:
        return arm
    if lmap.ternary_arms_positional and node.named_children:
        return node.named_children[-1]
    return None


def _is_flat_ternary(node: Node, lmap: LanguageNodeMap, in_markup: bool) -> bool:
    """A ternary that chooses rather than nests (see ``flat_ternary_kinds``).

    That is one rendered inside JSX, one with a JSX branch, or an arm of a
    chain (the else-arm, per ``_ternary_else_arm``, of a ternary of its kind).
    A ternary in another's ``consequence`` still nests: that is a decision
    inside a decision. Outside markup a branch must itself be JSX, so
    ``cond ? c2 && <A/> : x`` nests. Like an ``else if``, a flat ternary costs
    a flat +1 cognitive.
    """
    if node.type not in lmap.flat_ternary_kinds:
        return False
    if in_markup:
        return True
    parent = node.parent
    while parent is not None and parent.type == "parenthesized_expression":
        parent = parent.parent
    if parent is not None and parent.type == node.type:
        alternative = _unparen(_ternary_else_arm(parent, lmap))
        if alternative is not None and alternative.id == node.id:
            return True
    return any(
        (branch := _unparen(node.child_by_field_name(field))) is not None and is_markup(branch)
        for field in ("consequence", "alternative")
    )


_AND_TOKENS = (b"&&", b"and")
_OR_TOKENS = (b"||", b"or")
# A prefix ``!`` / ``not`` (Swift spells it ``bang``). A postfix one (``a!``)
# has a sibling before it, and Python's ``is not`` / ``not in`` are unnamed
# operator nodes: neither negates a condition.
_NEGATION_TOKENS = frozenset({"!", "not", "bang"})


def _operator_kind(node: Node) -> str:
    """``"and"`` / ``"or"`` for a boolean operator node, else its node type."""
    for tok in (node, *node.children):
        if tok.child_count == 0 and tok.text in _AND_TOKENS:
            return "and"
        if tok.child_count == 0 and tok.text in _OR_TOKENS:
            return "or"
    # Grammars with one node type per operator (Kotlin, Dart) name the kind.
    return node.type


def _is_negation(node: Node) -> bool:
    if node.type not in _NEGATION_TOKENS or node.prev_sibling is not None:
        return False
    return node.parent is not None and node.parent.is_named


def _count_boolean_ops_in_condition(
    node: Node, lmap: LanguageNodeMap
) -> tuple[int, set[str], bool]:
    """Count ``&&`` / ``||`` / ``and`` / ``or`` operators in a condition.

    Returns ``(count, operator kinds, negated)``. One kind and no negation
    is a flat chain (``a || b || c``) that reads as a list, not a knot.

    Walks the subtree rooted at *node* but does not descend into nested
    function bodies (lambdas / closures used as condition values are
    rare and would skew the count).
    """
    count = 0
    kinds: set[str] = set()
    negated = False
    if node is None:
        return count, kinds, negated
    stack: list[Node] = [node]
    while stack:
        cur = stack.pop()
        if cur is not node and (
            is_function_def(cur, lmap)
            or cur.type in lmap.lambda_kinds
            or is_extra_function_unit(cur, lmap)
        ):
            # Lambdas / arrow functions used as condition values (sort keys,
            # predicates) are a separate scope; their boolean operators are not
            # part of the enclosing branch's own decision logic.
            continue
        if _is_boolean_operator(cur, lmap):
            count += 1
            kinds.add(_operator_kind(cur))
        elif _is_negation(cur):
            negated = True
        for child in cur.children:
            stack.append(child)
    return count, kinds, negated


def _enclosing_construct(node: Node, lmap: LanguageNodeMap) -> str:
    if node.type in lmap.loop_kinds or is_call_loop(node, lmap):
        return "for" if "for" in node.type or is_call_loop(node, lmap) else "while"
    if node.type in lmap.case_kinds:
        return "case"
    if is_call_switch(node, lmap):
        return "case"
    if node.type in lmap.catch_kinds:
        return "catch"
    if node.type in lmap.branch_kinds:
        if node.type in _CONDITIONAL_STATEMENT_KINDS:
            return "if"
        if "ternary" in node.type or "conditional" in node.type:
            return "ternary"
        return "if"
    return "if"


def _fsharp_conditions(node: Node, lmap: LanguageNodeMap) -> list[Node] | None:
    """The condition parts of an F# construct, whose grammar names none ``condition``.

    ``None`` for any other node.
    """
    if node.type == "rules":
        # F# counts a ``match`` once at its ``rules`` wrapper, whose arms hold
        # the bodies: only their ``when`` guards are conditions. Guards of
        # several arms add up into one record (ceiling: one record per arm
        # would need the arms as case nodes, which scores flat matches high).
        return [g for arm in node.named_children if (g := arm.child_by_field_name("guard"))]
    if node.type in lmap.if_kinds and (guard := node.child_by_field_name("guard")):
        # A Python ``case`` guard is no ``if`` kind: it is its own branch node.
        return [guard]
    if node.type == "while_expression" and node.child_by_field_name("condition") is None:
        # ``while c do body`` names neither part: the condition comes first.
        return node.named_children[:1]
    return None


def _condition_subtrees(node: Node, lmap: LanguageNodeMap) -> list[Node]:
    """Best-effort: pull the *condition* parts out of a branch/loop node.

    Prefers the tree-sitter ``condition`` named field where exposed
    (Python, TS, Java, Rust, Go all use it for most branch shapes).
    Falls back to all direct children except recognised body fields and
    syntactic punctuation.
    """
    if node.type in lmap.foreach_kinds or node.type == "range_clause":
        return []
    if node.type == "call" and (is_call_branch(node, lmap) or is_call_loop(node, lmap)):
        # Elixir: the condition is the call's arguments; the ``do:`` keyword
        # body and the ``do_block`` are the body, not the condition.
        return condition_nodes(node)
    fsharp = _fsharp_conditions(node, lmap)
    if fsharp is not None:
        return fsharp
    cond = node.child_by_field_name("condition")
    if cond is not None:
        return [cond]
    # Python's ``X if C else Y`` names no fields: only the middle child is
    # the condition, so the arms' operators are not counted.
    named = node.named_children
    if lmap.ternary_arms_positional and node.type in lmap.flat_ternary_kinds and len(named) == 3:
        return [named[1]]
    # Switch case value (TS, Java)
    value = node.child_by_field_name("value")
    if value is not None and "case" in node.type:
        return [value]
    if node.type in lmap.case_kinds:
        head = _case_head(node, lmap)
        if head is not None:
            return head
    return _non_body_children(node, lmap)


# The token between a case's label and its body: ``case x:``, ``x ->``,
# ``x =>``, shell ``x)``.
_CASE_SEPARATORS = frozenset({":", "->", "=>", ")"})


def _case_head(node: Node, lmap: LanguageNodeMap) -> list[Node] | None:
    """The label part of a case arm, before its separator; ``None`` without one.

    A grammar whose arm body is not a named block (Swift ``statements``, C's
    bare statements after ``case x:``) would otherwise hand the whole body to
    the condition tally.
    """
    head: list[Node] = []
    for child in node.children:
        if not child.is_named and child.type in _CASE_SEPARATORS:
            return [c for c in head if c.type not in lmap.branch_kinds]
        if child.is_named:
            head.append(child)
    return None


_BLOCK_KINDS = frozenset({"block", "compound_statement", "statement_block", "braced_word"})


def _non_body_children(node: Node, lmap: LanguageNodeMap) -> list[Node]:
    """Direct named children of *node* minus bodies / blocks."""
    body_nodes: set[int] = set()
    for fname in _BODY_FIELD_NAMES:
        child = node.child_by_field_name(fname)
        if child is not None:
            body_nodes.add(child.id)
    # A ``case ... if guard`` guard is its own branch node and counts its
    # condition there.
    return [
        child
        for child in node.children
        if child.is_named
        and child.id not in body_nodes
        and child.type not in _BLOCK_KINDS
        and child.type not in lmap.branch_kinds
        and child.type != "range_clause"
    ]


def _collect_case_children(node: Node, lmap: LanguageNodeMap) -> list[Node]:
    """Collect all case/arm nodes from a switch/match node.

    In Rust, ``match_expression`` contains a ``match_block`` which in
    turn holds the ``match_arm`` nodes. Other languages may place cases
    directly under the switch node.  This helper handles both layouts.
    """
    if lmap.case_children is not None:
        return lmap.case_children(node)
    cases: list[Node] = []
    for child in node.children:
        if child.type in lmap.case_kinds:
            cases.append(child)
        else:
            # Descend one level into intermediate wrapper nodes (e.g.
            # ``match_block``) that are not themselves control flow.
            for grandchild in child.children:
                if grandchild.type in lmap.case_kinds:
                    cases.append(grandchild)
    return cases


# Arm node types that are a switch's ``default`` (TS, Go, Dart).
_DEFAULT_ARM_KINDS = frozenset({"switch_default", "default_case", "switch_statement_default"})
# The token or keyword that opens a ``default`` / ``else ->`` arm (C, C#,
# Kotlin, Swift, Java's ``switch_label``).
_DEFAULT_TOKENS = frozenset({"default", "else", "default_keyword"})
# A catch-all pattern: Rust / Scala / Python / C# ``_``, shell ``*)``.
_WILDCARD_TEXTS = frozenset({b"_", b"*"})
# A case guard, per grammar (Scala, Python, Swift).
_GUARD_KINDS = frozenset({"guard", "if_clause", "where_clause"})


def _is_default_arm(arm: Node) -> bool:
    """A ``default`` / ``else ->`` / ``_`` arm: where the dispatch lands when no case
    matched, not a decision of its own."""
    if arm.type in _DEFAULT_ARM_KINDS:
        return True
    if not arm.children:
        return False
    first = arm.children[0]
    if first.type == "switch_label":
        first = first.children[0] if first.children else first
    if first.type in _DEFAULT_TOKENS:
        return True
    head = first if first.is_named else (arm.named_children or [first])[0]
    # ``case _ if c`` / ``case _ where c`` decides on its guard: a case.
    guarded = arm.child_by_field_name("guard") is not None or any(
        c.type in _GUARD_KINDS for c in arm.named_children
    )
    return head.text in _WILDCARD_TEXTS and not guarded


def _has_subject(node: Node) -> bool:
    """A subjectless ``switch {}`` / ``when {}`` / ``case`` is an ``if`` chain."""
    if node.type == "expression_switch_statement":
        return node.child_by_field_name("value") is not None
    if node.type == "when_expression":
        return any(c.type == "when_subject" for c in node.children)
    if node.type == "case" and any(c.type == "when" for c in node.children):
        return node.child_by_field_name("value") is not None
    # Elixir ``cond do`` tests conditions, not a value: an ``if`` chain.
    return not is_cond(node)


class _Arms(NamedTuple):
    """How a switch's arms count: ``flat`` ones not at all, ``counted`` ones one
    point each, and the switch one point for its simple cases (``point``)."""

    flat: set[int]
    counted: set[int]
    point: bool


def _split_arms(node: Node, lmap: LanguageNodeMap) -> _Arms:
    """Sort a switch's arms by how they count.

    A ``default`` / ``else`` / ``_`` arm is never a case. A case whose arm
    holds no control flow (no ``if`` / loop / switch, no multi-statement
    ``block``) is one more value of the dispatch: the simple cases count one
    point together, on the switch. A case with control flow of its own counts
    one point, so one ``if`` in one arm leaves the other arms flat.

    A switch with no subject (``when { }``, Go ``switch { }``) is an ``if`` /
    ``else if`` chain once any arm has control flow: then each case counts.
    Python's ``match_statement`` always keeps one point per case: ``match`` /
    ``case`` is pattern matching, the same decision as ``if`` / ``elif`` (a
    3-arm ``match`` would score 2 against the equivalent ``if`` / ``elif``'s 4).
    Tcl's ``switch`` (glob / regexp / exact patterns) is pattern matching in
    the same sense, and so are Elixir's ``case`` / ``receive`` / ``cond``
    (``arms_are_decisions``), whose clauses are paths as a ``def``'s are. A
    ``cond`` ends in ``true ->``, its ``else``.
    """
    complex_types = lmap.branch_kinds | lmap.loop_kinds | lmap.switch_kinds
    call_texts = call_control_texts(lmap)
    arms = _collect_case_children(node, lmap)
    cond_chain = is_cond(node)
    cases = [
        arm
        for arm in arms
        if not _is_default_arm(arm) and not (cond_chain and is_catch_all_condition(arm))
    ]
    defaults = {arm.id for arm in arms} - {c.id for c in cases}
    tangled = {c.id for c in cases if _subtree_contains_complex(c, complex_types, call_texts)}
    pattern_matching = (
        node.type == "match_statement"
        or _effective_kind(node, lmap) == "tcl_switch"
        or (lmap.arms_are_decisions and is_call_switch(node, lmap))
    )
    if pattern_matching or (tangled and not _has_subject(node)):
        tangled = {c.id for c in cases}
    simple = {c.id for c in cases} - tangled
    return _Arms(defaults | simple, tangled, bool(simple))


def _subtree_contains_complex(
    arm_node: Node, complex_types: frozenset[str], call_texts: frozenset[str] = frozenset()
) -> bool:
    """Return True if *arm_node*'s subtree contains complex control flow.

    A ``block`` with more than one statement is also considered complex.
    """
    stack: list[Node] = list(arm_node.children)
    while stack:
        cur = stack.pop()
        if cur.type in complex_types or (
            call_texts and cur.type == "call" and call_target_text(cur) in call_texts
        ):
            return True
        # A block with multiple named children (statements) is complex.
        if cur.type == "block":
            named_children = [c for c in cur.children if c.is_named and "comment" not in c.type]
            if len(named_children) > 1:
                return True
        for child in cur.children:
            stack.append(child)
    return False


def _is_decision_body(body_node: Node, lmap: LanguageNodeMap) -> bool:
    """True when a function's body is one expression that is itself a decision.

    The walk reads a body's *children*, which is right for a block (its
    statements) and wrong for an expression body, whose own node is the
    ternary, ``if``, ``match`` or ``&&`` chain: its increment was never charged.
    A block, a function node standing in for a body-less function, and a
    wrapper node around the expression (C# ``=>`` members, Kotlin ``= expr``)
    are unchanged: the first two have no decision of their own, and the wrapper's
    children already include the expression.
    """
    # The dispatch pass hands the walk a stand-in holding only ``children``.
    kind = getattr(body_node, "type", None)
    if kind is None or kind in lmap.block_kinds or is_function_def(body_node, lmap):
        return False
    if not body_node.is_named:
        return False
    return (
        kind in lmap.branch_kinds
        or kind in lmap.loop_kinds
        or kind in lmap.case_kinds
        or kind in lmap.catch_kinds
        or kind in lmap.switch_kinds
        or is_call_branch(body_node, lmap)
        or is_call_loop(body_node, lmap)
        or is_call_switch(body_node, lmap)
        or _is_boolean_operator(body_node, lmap)
    )


def _stops_at_unit(node: Node, lmap: LanguageNodeMap, tally: BodyTally | None, scope: int) -> bool:
    """Whether the CCN walk stops at *node*, a unit measured on its own.

    A nested function, or a named lambda, whose subtree the facts *tally*
    still reads the way the walk would have.
    """
    node_type = node.type
    if (
        is_function_def(node, lmap)
        and not (lmap.local_value is not None and lmap.local_value(node))
    ) or is_extra_function_unit(node, lmap):
        return True
    if node_type not in lmap.lambda_kinds or not is_named_lambda(node, lmap):
        return False
    if tally is not None:
        _tally_only(node, tally, lmap, scope)
    return True


def _tally_only(node: Node, tally: BodyTally, lmap: LanguageNodeMap, scope: int) -> None:
    """Count *node*'s subtree into *tally* the way the CCN walk's visits would.

    A named lambda is a unit of its own for the complexity
    metrics, but the facts of the function holding it still read it as the
    lambda it is (a scope of its own that shares the receiver), so they come
    out the same as when the walk descended it.
    """
    watched = tally.kinds.watched
    stack: list[tuple[Node, int]] = [(node, scope)]
    while stack:
        cur, cur_scope = stack.pop()
        if is_function_def(cur, lmap):
            continue
        if cur.type in watched:
            cur_scope = step(tally, cur, cur_scope)
        stack.extend((child, cur_scope) for child in reversed(cur.children))


def _effective_kind(node: Node, lmap: LanguageNodeMap) -> str:
    """*node*'s type, or the control-flow kind a generic command stands for."""
    if lmap.command_kind is not None and node.is_named:
        kind = lmap.command_kind(node)
        if kind is not None:
            return kind
    return node.type


def _walk_function_body(
    body_node: Node,
    lmap: LanguageNodeMap,
    deepest: list[int] | None = None,
    tally: BodyTally | None = None,
) -> tuple[int, int, int, int, list[ConditionComplexity]]:
    """Recursive AST walk. Returns (ccn, max_nesting, cognitive, bumps,
    complex_conditions).

    Starts CCN at 1 (the entry path). Nested function bodies, and the
    bodies of JS/TS arrow functions bound to a name
    (:func:`.ast_utils.is_named_lambda`), are skipped — they will
    (or already did) produce their own ``FunctionComplexity``.

    ``bumps`` counts how many *direct* children of the function body
    contain nested control flow that reaches a depth of ≥ 2. A function
    with several heavy independent branches has repeated nesting.

    ``complex_conditions`` is an additive side-channel — collected for
    every branch/loop/case construct encountered. The CCN / cognitive
    accumulation logic is unchanged.

    ``deepest``, when given, is filled with the 1-indexed ``[start, end]``
    lines of the first block that reaches the function's deepest nesting,
    widened to the nearest enclosing control-flow block of at least
    :data:`MIN_BLOCK_LINES` lines: where a reader starts flattening it. A
    one-line branch is too small to name as the place to start. Also a
    side-channel only.

    ``tally``, when given, is filled on the same visits by :func:`body_facts.step`.
    An expression body (``async () => await f()``) is a node the facts read
    too, so the body root is counted when it is not the function itself.
    """

    ccn = 1
    max_nesting = 0
    cognitive = 0
    bumps = 0
    conditions: list[ConditionComplexity] = []

    # Arms of a "flat" match are not counted at all; arms of any other
    # switch count toward CCN but sit in the level their switch opened.
    flat_arm_ids: set[int] = set()
    switch_arm_ids: set[int] = set()
    # Dart ``on T { }`` handlers with no ``catch``: see ``_bare_on_handlers``.
    bare_handler_ids: set[int] = set()
    deepest_depth = 0
    deepest_node: list[Node] = []

    def _recurse(node: Node, depth: int, in_markup: bool = False, scope: int = 0) -> None:
        nonlocal ccn, max_nesting, cognitive, deepest_depth

        # Don't descend into nested function bodies — they're walked
        # separately at the top level. Lambdas / arrow functions DO
        # contribute to the enclosing function's complexity, unless one is
        # bound to a name: that is a unit of its own too.
        node_type = node.type
        if _stops_at_unit(node, lmap, tally, scope):
            return
        if _recurse_preproc_arms(node, depth, in_markup, scope):
            return
        if tally is not None and node_type in tally.kinds.watched:
            scope = step(tally, node, scope)

        nesting_increment = 0
        ccn_increment = 0
        inline_increment = 0

        is_flat_match_arm = node.id in flat_arm_ids
        is_switch_arm = node.id in switch_arm_ids
        kind = _effective_kind(node, lmap)
        role = call_role(node, lmap)

        # ``node.is_named`` guards grammars (Ruby) whose keyword tokens share
        # the node-type name of their parent node (an ``if`` node contains an
        # unnamed ``if`` token of type ``"if"``): only the named node is the
        # control-flow construct — without the guard every Ruby branch/loop
        # would double-count.
        if is_flat_match_arm:
            # Flat match arms: no CCN increment, no nesting increment.
            conditions.extend(_compound_condition(node, lmap))
        elif node.is_named and (
            kind in lmap.branch_kinds
            or kind in lmap.loop_kinds
            or kind in lmap.case_kinds
            or kind in lmap.catch_kinds
            or role in ("branch", "loop")
        ):
            ccn_increment = 1
            # Steps of an Elixir ``with`` / filters of a ``for``: flat points
            # in the construct's own head.
            if role is not None and lmap.inline_decisions is not None:
                inline_increment = lmap.inline_decisions(node)
            # An ``else if`` / ``elif`` chain arm, a ternary chain arm or
            # markup choice, and a comprehension / case-guard filter are flat:
            # charge the extra branch (ccn) but do not open a new nesting
            # level for them. So is a switch arm: its switch already opened
            # the level (Sonar's cognitive complexity spec).
            if not (
                is_switch_arm
                or node.type in _FLAT_BRANCH_KINDS
                or _is_elif_continuation(node)
                or _is_flat_ternary(node, lmap, in_markup)
            ):
                nesting_increment = 1
            # Side-channel: does not affect ccn/cognitive (boolean operators
            # are still tallied independently by the regular recursion below).
            # A command-named construct has no condition field to read.
            if kind == node.type:
                conditions.extend(_compound_condition(node, lmap))
        elif node.id in bare_handler_ids:
            # A bare ``on T { }`` handler branches and nests like a catch clause.
            ccn_increment = nesting_increment = 1
        elif node.is_named and node.type in lmap.try_kinds:
            # TRY neither branches nor nests: each catch opens the level for
            # its own body, and the guarded and finally bodies stay at the
            # try's depth (Sonar's cognitive complexity spec).
            bare_handler_ids.update(_bare_on_handlers(node))
        elif node.is_named and (kind in lmap.switch_kinds or role == "switch"):
            arms = _split_arms(node, lmap)
            flat_arm_ids.update(arms.flat)
            switch_arm_ids.update(arms.counted)
            ccn_increment = int(arms.point)
            # The switch opens one nesting level for its whole body; each
            # case adds CCN only.
            nesting_increment = 1
        elif node.is_named and node.type in lmap.clause_group_kinds:
            # An Elixir ``fn`` with several clauses: the first is the base path,
            # each further one a decision that sits in the level it is in.
            clauses = _collect_case_children(node, lmap)
            if clauses:
                flat_arm_ids.add(clauses[0].id)
                switch_arm_ids.update(c.id for c in clauses[1:])
        elif _is_boolean_operator(node, lmap):
            ccn_increment = 1

        ccn += ccn_increment + inline_increment
        cognitive += inline_increment
        new_depth = depth + nesting_increment
        if nesting_increment:
            # Cognitive complexity: each nesting node adds (1 + depth).
            cognitive += 1 + depth
        elif ccn_increment and not is_switch_arm:
            # Flat +1 for boolean operators (no nesting impact). A switch arm
            # adds none: its switch carries the cognitive cost.
            cognitive += 1

        if new_depth > max_nesting:
            max_nesting = new_depth
        if deepest is not None and nesting_increment and new_depth > deepest_depth:
            deepest_depth = new_depth
            deepest_node[:] = [node]

        # Markup context ends at a callback (a handler inside JSX is logic) and
        # at call arguments and object literals (a value, not a rendered
        # choice). Only arrows need the reset: the walk never descends into
        # other function kinds.
        child_markup = (
            (in_markup or is_markup(node))
            and node.type not in lmap.lambda_kinds
            and node.type not in _MARKUP_VALUE_KINDS
        )
        for child in node.children:
            _recurse(child, new_depth, child_markup, scope)

    def _recurse_preproc_arms(node: Node, depth: int, in_markup: bool, scope: int) -> bool:
        """Walk a ``#if`` / ``#elif`` / ``#else`` chain, keeping the largest arm.

        Returns ``True`` when ``node`` is such a block (with or without an
        ``#else``) and was walked here, so
        ``_recurse`` does not descend into it again; ``False`` for every other node.

        Each arm starts from the same CCN and cognitive baseline; afterwards the
        arm with the highest (ccn, cognitive) delta is the one that stays added.
        An ``#elif`` chain and nested blocks fall out of the same rule, because
        nested blocks reach this function again through ``_recurse``. Nesting
        depth, conditions and the side channels still see every arm: those lines
        exist in the source, and a flagged condition in any arm is worth showing.

        The ``#if`` / ``#elif`` condition itself is skipped: the compiler decides
        it, so its ``||`` / ``&&`` are not branches the built function takes.
        """
        nonlocal ccn, cognitive
        if node.type not in _PREPROC_CONDITIONAL_KINDS:
            return False
        base_ccn, base_cognitive = ccn, cognitive
        best_ccn, best_cognitive = 0, 0
        arm: Node | None = node
        while arm is not None:
            alternative = arm.child_by_field_name("alternative")
            condition = arm.child_by_field_name("condition")
            skipped = {c.id for c in (alternative, condition) if c is not None}
            ccn, cognitive = base_ccn, base_cognitive
            for child in arm.children:
                if child.id not in skipped:
                    _recurse(child, depth, in_markup, scope)
            best_ccn, best_cognitive = max(
                (best_ccn, best_cognitive), (ccn - base_ccn, cognitive - base_cognitive)
            )
            arm = alternative
        ccn, cognitive = base_ccn + best_ccn, base_cognitive + best_cognitive
        return True

    if _is_decision_body(body_node, lmap):
        # An expression body (``(a, b) => a && b ? 1 : 2``, Scala ``= if (a) 1
        # else 2``, a Python lambda) is the decision itself, not a container of
        # statements: visit it as the one node it is, exactly as the block twin
        # visits its ``return``'s expression. ``_recurse`` runs the body facts
        # step for it, so the root step below is skipped.
        outer_max = max_nesting
        max_nesting = 0
        _recurse(body_node, 0)
        max_nesting = max(outer_max, max_nesting)
        if max_nesting >= 2:
            bumps += 1
    else:
        root_scope = 0
        if (
            tally is not None
            and body_node.type in tally.kinds.watched
            and body_node.type not in lmap.function_kinds
            and body_node.type not in lmap.lambda_kinds
        ):
            root_scope = step(tally, body_node, 0)
        for child in body_node.children:
            # Per-child peak depth: temporarily swap max_nesting out so we
            # can read just this child's contribution, then restore.
            outer_max = max_nesting
            max_nesting = 0
            _recurse(child, 0, scope=root_scope)
            child_peak = max_nesting
            max_nesting = max(outer_max, child_peak)
            if child_peak >= 2:
                bumps += 1

    if deepest is not None and deepest_node:
        block = _widened_block(deepest_node[0], body_node, lmap)
        deepest[:] = [block.start_point[0] + 1, block.end_point[0] + 1]
    return ccn, max_nesting, cognitive, bumps, conditions


def _compound_condition(node: Node, lmap: LanguageNodeMap) -> list[ConditionComplexity]:
    """The compound boolean ops in *node*'s condition, as one record or none."""
    op_count = 0
    op_kinds: set[str] = set()
    negated = False
    subtrees = _condition_subtrees(node, lmap)
    for sub in subtrees:
        sub_count, sub_kinds, sub_negated = _count_boolean_ops_in_condition(sub, lmap)
        op_count += sub_count
        op_kinds |= sub_kinds
        negated = negated or sub_negated
    if op_count == 0:
        return []
    return [
        ConditionComplexity(
            line=node.start_point[0] + 1,
            operator_count=op_count,
            enclosing_construct=_enclosing_construct(node, lmap),
            flat_chain=len(op_kinds) == 1
            and (not negated or all(_is_flat_list(sub, lmap) for sub in subtrees)),
        )
    ]


# Grouping parentheses (and C's ``if (...)`` clause), per grammar.
_PAREN_KINDS = frozenset(
    {"parenthesized_expression", "parenthesized_statements", "exprParens", "condition_clause"}
)
# Name tokens an operand can test, per grammar.
_NAME_KINDS = frozenset({"name", "constant", "variable_name", "instance_variable"})
# A bare flag: a name or a member read off one, with no call or comparison.
_FLAG_KINDS = frozenset(
    {
        "member_expression",
        "field_expression",
        "field_access",
        "navigation_expression",
        "member_access_expression",
        "selector_expression",
        "attribute",
    }
)
_OPERATOR_TEXTS = frozenset({b"&&", b"||", b"and", b"or"})
_NOT_TEXTS = frozenset({b"!", b"not"})


def _negated_operand(node: Node) -> Node | None:
    """What a prefix ``!`` / ``not`` node negates, ``None`` for any other node."""
    first = node.children[0] if node.children else None
    if first is None or (first.text not in _NOT_TEXTS and first.type != "kNot"):
        return None
    named = node.named_children
    return named[-1] if named and named[-1] != first else None


def _strip(node: Node) -> tuple[Node, bool]:
    """*node* without grouping parentheses or a prefix ``!`` / ``not``, and
    whether a negation was stripped."""
    negated = False
    while True:
        if node.type in _PAREN_KINDS and len(node.named_children) == 1:
            node = node.named_children[0]
        elif (operand := _negated_operand(node)) is not None:
            node, negated = operand, True
        else:
            return node, negated


def _is_operator(node: Node, lmap: LanguageNodeMap) -> bool:
    """An operator token, not an operand: ``&&`` / ``kAnd`` / Dart's operator node."""
    return node.text in _OPERATOR_TEXTS or (node.child_count == 0 and _is_boolean_operator(node, lmap))


def _chain_operands(node: Node, lmap: LanguageNodeMap, top: bool = True) -> list[Node] | None:
    """The operands of a chain of boolean operators, each stripped.

    ``None`` when a negation covers a sub-chain (``a && !(b && c)``): De Morgan,
    not a list. One over the whole chain (``!(a || b)``) is "none of" the list.
    """
    node, negated = _strip(node)
    is_chain = (_is_boolean_operator(node, lmap) and node.child_count > 0) or any(
        _is_operator(c, lmap) for c in node.children
    )
    if not is_chain:
        return [node]
    if negated and not top:
        return None
    out: list[Node] = []
    for child in node.named_children:
        if _is_operator(child, lmap):
            continue
        operands = _chain_operands(child, lmap, top=False)
        if operands is None:
            return None
        out.extend(operands)
    return out


# Names every operand of a method can share without testing one value.
_RECEIVER_NAMES = frozenset({b"self", b"this", b"super", b"nil", b"null", b"true", b"false"})
_CALLEE_FIELDS = ("function", "method", "name")
_MEMBER_FIELDS = ("property", "attribute", "field", "name", "selector")


def _callee_ids(node: Node) -> set[int]:
    """Ids of the names *node* calls (``strcmp``, ``s.startsWith``'s ``startsWith``)."""
    ids: set[int] = set()
    stack = [node]
    while stack:
        cur = stack.pop()
        stack.extend(cur.children)
        if cur.child_by_field_name("arguments") is None and cur.type != "message_expression":
            continue
        callee = next(filter(None, map(cur.child_by_field_name, _CALLEE_FIELDS)), None)
        if callee is None:
            continue
        ids.add(callee.id)
        member = next(filter(None, map(callee.child_by_field_name, _MEMBER_FIELDS)), None)
        if member is not None:
            ids.add(member.id)
    return ids


def _is_member_name(node: Node) -> bool:
    """The member part of a member read (``kind`` in ``a->kind``), not its base."""
    parent = node.parent
    if parent is None or parent.type not in _FLAG_KINDS:
        return False
    return any(
        (member := parent.child_by_field_name(f)) is not None and member.id == node.id
        for f in _MEMBER_FIELDS
    )


def _names(node: Node) -> set[bytes]:
    """The value names *node* tests: not the functions it calls, not ``self``."""
    called = _callee_ids(node)
    found: set[bytes] = set()
    stack = [node]
    while stack:
        cur = stack.pop()
        stack.extend(cur.children)
        if cur.id in called or cur.text is None or cur.text in _RECEIVER_NAMES:
            continue
        if _is_member_name(cur):
            # ``a->kind`` and ``b->kind`` test different values.
            continue
        if "identifier" in cur.type or cur.type in _NAME_KINDS:
            found.add(cur.text)
    return found


def _is_flag(node: Node) -> bool:
    """A bare name, or a member read off one: ``ready``, ``self.done``."""
    if "identifier" in node.type or node.type in _NAME_KINDS:
        return True
    return node.type in _FLAG_KINDS and all(_is_flag(c) for c in node.named_children)


def _is_flat_list(condition: Node, lmap: LanguageNodeMap) -> bool:
    """A one-operator chain that negates whole operands, never a sub-chain, and is
    a list: every operand a bare flag (``!a || !b || c``), or every operand
    testing one name (``!strcmp(name, ".") || !strcmp(name, "..")``).

    ``!(a || b || c)`` over such a list is the same list ("none of").
    """
    operands = _chain_operands(condition, lmap)
    if operands is None or len(operands) < 2:
        return False
    for operand in operands:
        stack = [operand]
        while stack:
            cur = stack.pop()
            if _is_boolean_operator(cur, lmap):
                return False
            stack.extend(cur.children)
    if all(_is_flag(o) for o in operands):
        return True
    return bool(set.intersection(*(_names(o) for o in operands)))


def _bare_on_handlers(try_node: Node) -> list[int]:
    """Ids of the type node opening each Dart ``on T { }`` handler.

    The grammar gives ``on T catch (e)`` and ``catch (e)`` a ``catch_clause``
    but leaves a bare ``on T`` as loose tokens beside its block, so the walk
    counts the type node in its place. Other grammars have no ``on`` token here.
    """
    out: list[int] = []
    arm: Node | None = None
    after_on = False
    for child in try_node.children:
        if child.type == "on":
            after_on, arm = True, None
        elif child.type == "catch_clause":
            after_on, arm = False, None
        elif after_on and arm is None and child.is_named:
            arm = child
        elif child.type == "block" and arm is not None:
            out.append(arm.id)
            after_on, arm = False, None
    return out


#: The smallest block named as the place to start flattening a function.
MIN_BLOCK_LINES = 4


def _widened_block(node: Node, body_node: Node, lmap: LanguageNodeMap) -> Node:
    """*node*, or its nearest enclosing control-flow block spanning at least
    :data:`MIN_BLOCK_LINES` lines, never past the function body."""
    kinds = (
        lmap.branch_kinds
        | lmap.loop_kinds
        | lmap.case_kinds
        | lmap.catch_kinds
        | lmap.try_kinds
        | lmap.switch_kinds
    )
    cur: Node | None = node
    while cur is not None and cur != body_node:
        if cur.type in kinds and cur.end_point[0] - cur.start_point[0] + 1 >= MIN_BLOCK_LINES:
            return cur
        cur = cur.parent
    return node
