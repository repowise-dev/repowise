"""Per-language tree-sitter control-flow node-type maps.

The walker is language-agnostic — language differences live entirely in
the dicts below. Each entry maps that language's tree-sitter node-type
names to the walker's abstract categories:

- ``BRANCH``    — adds 1 to CCN, 1 to nesting, 1 + nesting to cognitive.
- ``LOOP``      — same as BRANCH.
- ``TRY``       — adds 1 to CCN per ``catch``/``except`` clause; the
                  ``TRY`` block itself adds no CCN and no nesting.
- ``CATCH``     — adds 1 to CCN, 1 to nesting; the catch clause.
- ``SWITCH``    — case dispatch root; counts each case as a branch.
- ``CASE``      — adds 1 to CCN, 1 to nesting per case.
- ``BOOLEAN_OP``— adds 1 to CCN for each ``&&``/``||`` operator. Does
                  not affect nesting.
- ``FUNCTION``  — function/method definition (walker entry point).
- ``LAMBDA``    — anonymous function. Treated as ``FUNCTION`` for
                  nested-walker recursion but does not emit its own
                  ``FunctionComplexity``.
- ``CLASS``     — (optional) node type(s) that group methods for
                  class-level metrics (LCOM4 / god-class). Opt-in per
                  language via ``class_kinds`` / ``self_identifiers`` /
                  ``member_access_kinds`` — see the dataclass below.
- ``ASSERT``    — (optional) statement / call node type(s) used to detect
                  test-assertion runs (test-quality smells). Opt-in per
                  language via ``assert_kinds`` / ``assert_call_kinds``.

Control-flow maps cover all eleven full-tier languages (Python, TypeScript,
JavaScript, Go, Java, Kotlin, Rust, C++, C#, Scala, Ruby) plus their aliases
and Dart; class-level maps cover all of those except Go (no class-grouping
node). Adding a language, at either tier, is purely additive here.

Two cross-language heuristic notes: (1) Java, C#, C++ and Kotlin reach their
own members without a receiver (bare ``field`` rather than ``this.field``), so
those maps name their field declarations and binding forms and LCOM4 counts a
bare name that resolves to a declared field or sibling method; languages
without that mapping count explicit receivers only; (2) flat
``switch``/``when``/``match`` arms count once for the dispatch, not per arm.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property

from tree_sitter import Node

from ....ingestion.cpp_export_macros import misread_scope_keyword
from ....ingestion.extractors.tcl import (
    is_tcl_switch_arm,
    is_tcl_switch_arm_body,
    tcl_switch_arm_bodies,
)
from .elixir import call_target_text, has_body, inline_decisions


@dataclass(frozen=True)
class LanguageNodeMap:
    function_kinds: frozenset[str]
    lambda_kinds: frozenset[str]
    branch_kinds: frozenset[str]
    loop_kinds: frozenset[str]
    try_kinds: frozenset[str]
    catch_kinds: frozenset[str]
    switch_kinds: frozenset[str]
    case_kinds: frozenset[str]
    boolean_operator_kinds: frozenset[str]
    # Some languages place && / || as the *type* of the binary operator
    # node itself (Rust: ``&&`` is the operator text inside a
    # ``binary_expression``). For those, ``boolean_operator_kinds`` is
    # empty and we sniff operator text via this set of node types whose
    # text content equals ``&&`` or ``||``.
    boolean_operator_text_kinds: frozenset[str] = frozenset()
    # Ternary node kind(s) that choose rather than nest: an arm of a chain
    # (``a ? x : b ? y : z``, a dispatch) or a choice between markup (JSX).
    # Still a CCN point; no nesting level. Empty keeps every ternary nesting.
    flat_ternary_kinds: frozenset[str] = frozenset()
    # Some grammars spell a ternary's branches positionally instead of naming
    # them ``consequence`` / ``alternative`` (Python's ``X if C else Y`` has no
    # field names: the arms are its first and last named children). For those
    # the else-arm is the node's last named child, so a chain arm can still be
    # located by position and recognised as flat.
    ternary_arms_positional: bool = False
    # Loop node kinds that walk a collection (``for x in xs``) and test no
    # condition: the iterable is a value, so its boolean operators are not a
    # compound condition. Grammars that share one node for both loop shapes
    # (Go, Dart, Objective-C) are left out.
    foreach_kinds: frozenset[str] = frozenset()

    # ------------------------------------------------------------------
    # Class-level analysis (LCOM4 / god-class). All three fields default
    # to empty, which makes class-level metrics OPT-IN per language:
    #
    #   * ``class_kinds`` empty  → no classes are emitted for this
    #     language at all (e.g. Go, where methods attach to types via an
    #     external receiver rather than nesting in a class body).
    #   * ``self_identifiers`` / ``member_access_kinds`` empty or wrong →
    #     no self/this member references are detected, so the LCOM4
    #     computation falls back to the "no signal" value (``lcom4 = 1``)
    #     rather than guessing. This is the safety valve that keeps the
    #     ``low_cohesion`` biomarker from false-firing on a language whose
    #     member-access node type we have not yet mapped.
    #
    # To add class-level support for a new language: set ``class_kinds``
    # to the node type(s) that group methods (a class body, or Rust's
    # ``impl`` block), ``self_identifiers`` to the receiver token(s) that
    # denote the instance (``self`` / ``this`` / ``$this`` / ``cls``), and
    # ``member_access_kinds`` to the node type(s) for ``receiver.member``
    # access. The receiver and member-name children are pulled out by the
    # generic field-name probe in ``ast_utils.self_member_name`` (it tries
    # the ``object``/``value`` and ``property``/``attribute``/``field``/
    # ``name`` fields, then falls back to positional children), so most
    # tree-sitter grammars need only the node-type names below.

    # Node types that group methods into a cohesive unit for LCOM4.
    class_kinds: frozenset[str] = frozenset()
    # Receiver tokens denoting "this instance" (text-matched).
    self_identifiers: frozenset[str] = frozenset()
    # Node types representing ``receiver.member`` / ``receiver->member``
    # access (both field reads and method calls — both count as a member
    # reference for cohesion).
    member_access_kinds: frozenset[str] = frozenset()
    # Implicit receivers (Java / C# / C++ / Kotlin read a field as bare
    # ``index`` and call a sibling as bare ``id()``). All four default to
    # empty, which keeps a language on explicit ``this.x`` evidence only:
    #
    #   * ``field_decl_kinds`` -- class-body node types that declare instance
    #     state (fields, C# properties). A bare identifier naming one of these,
    #     or a sibling method, counts as a member reference.
    #   * ``binding_kinds`` -- node types that bind a parameter or local inside
    #     a method; a name bound anywhere in the method shadows the member.
    #   * ``identifier_kinds`` -- the grammar's name token types.
    #   * ``nested_type_kinds`` -- type declarations that are not cohesion
    #     units themselves (a Java ``enum`` or ``record`` nested in a class)
    #     but own their members, so the outer class must not collect them.
    field_decl_kinds: frozenset[str] = frozenset()
    binding_kinds: frozenset[str] = frozenset()
    identifier_kinds: frozenset[str] = frozenset()
    nested_type_kinds: frozenset[str] = frozenset()
    # Identifiers differ only by case in the language (Pascal): a bare name
    # matches a declared member whatever its spelling, and a parameter shadows
    # a field in any spelling.
    case_insensitive_names: bool = False
    # Class-body declarations of a named alias for a field or method: a
    # property whose ``getter`` / ``setter`` fields name its targets. A
    # reference to the property is a reference to those targets, and the
    # property is never state of its own.
    property_kinds: frozenset[str] = frozenset()
    # Count only cohesion components that hold state (two or more fields), as
    # implicit-receiver languages always do. For an explicit-receiver language
    # whose methods routinely touch one field or none: Rust setters, getters
    # and ``match self`` arms, and ``new()`` with no ``self`` at all.
    cohesion_counts_state_only: bool = False
    # Whether a class node extends another class (implementing interfaces does
    # not count). Its methods may use inherited members this pass cannot see
    # (an MVC controller's ``ModelState``, a web component's ``this.template``),
    # so its cohesion groups are not a class of their own. ``None`` where the
    # heritage syntax is not read.
    extends_class: Callable[[Node], bool] | None = None
    # A file is one program whose units share its data (a COBOL program's
    # paragraphs read one WORKING-STORAGE and run by ``PERFORM ... THRU``),
    # so no unit can move to another file: Split File never applies.
    file_is_one_program: bool = False

    # ------------------------------------------------------------------
    # Assertion detection (test-quality smells). Both fields default to
    # empty, making assertion-block detection OPT-IN per language:
    #
    #   * ``assert_kinds`` — statement node types that ARE assertions on
    #     their own (Python/Java ``assert_statement``).
    #   * ``assert_call_kinds`` — call node types to inspect for an
    #     assertion *call* (``assertEqual`` / ``expect`` / ``assert_eq!``).
    #     A statement counts as an assertion when its expression is a call
    #     of one of these kinds whose callee name starts with ``assert`` or
    #     ``expect``, or which the language's row in ``asserts/lexicon.py``
    #     names. These fields say which nodes to look at; that file says which
    #     names count (see ``assertions._assertion_tier``).
    #
    # Consumed by ``large_assertion_block`` / ``duplicated_assertion_block``
    # (both fire only on test files) and by ``mock_saturated_test``. A language
    # that maps neither field produces no assertion facts at all — never a
    # false positive, and no vocabulary row can give it any.
    assert_kinds: frozenset[str] = frozenset()
    assert_call_kinds: frozenset[str] = frozenset()
    #   * ``expr_stmt_kinds`` — this language's wrapper node type(s) for "an
    #     expression used as a full statement", when that wrapper is not
    #     literally named ``expression_statement`` (most grammars this pass
    #     already serves use that exact name, hardcoded in
    #     ``assertions._assertion_tier``; Pascal's is called ``statement``).
    #     Empty by default: a grammar whose wrapper IS ``expression_statement``
    #     needs nothing here, and one with no wrapper at all (a call sits
    #     directly in the statement list, e.g. Kotlin) needs nothing here
    #     either -- ``stmt.type in assert_call_kinds`` already matches it.
    expr_stmt_kinds: frozenset[str] = frozenset()

    # ------------------------------------------------------------------
    # Performance pass (io_in_loop / string_concat_in_loop /
    # blocking_sync_in_async). Both fields default to empty, making the
    # perf pass OPT-IN per language:
    #
    #   * ``call_kinds`` — node type(s) for a call expression (Python
    #     ``call``; JS/TS ``call_expression``). The perf walker needs these
    #     to find execution sinks; a language that maps none produces no
    #     perf hits (never a false positive).
    #   * ``async_function_kinds`` — function node type(s) that are
    #     *syntactically* async (Python ``async_function_definition``). Used
    #     by ``blocking_sync_in_async``. Languages whose async-ness is a
    #     modifier token on a shared node type (TS ``async`` arrow/function)
    #     are additionally sniffed for an ``async`` child token by the
    #     walker, so this set only needs the dedicated async node types.
    call_kinds: frozenset[str] = frozenset()
    async_function_kinds: frozenset[str] = frozenset()
    # Statement-wrapper node type(s) that MAY wrap a call with no ``call_kinds``
    # node at all -- a parenless call (Pascal's ``Q.Open;``, valid for any
    # zero-argument procedure). Every wrapped statement of this kind reaches
    # ``PerfDialect.bare_statement_call``, which returns the node to treat as
    # the call (typically the wrapper's sole named child) or ``None`` when the
    # statement is not a call at all (Pascal's bare ``Exit;`` / ``inherited;``
    # take this same wrapper shape and correctly return ``None``). Empty by
    # default: a language whose call site always has its own dedicated node
    # (most grammars) needs neither this field nor the hook.
    bare_call_wrapper_kinds: frozenset[str] = frozenset()

    # ------------------------------------------------------------------
    # Dataflow def/use pass (intra-procedural CFG + reaching definitions).
    # All three default to empty, making the read-vs-write distinction
    # OPT-IN per language: a language that maps none produces no def/use
    # signal (and so no reaching definitions), the safe "no signal" default.
    # The per-language ``DefUseDialect`` (``dataflow/dialects/``) consumes
    # these to recognise the assignment shapes whose targets are writes.
    #
    #   * ``assignment_kinds`` — node type(s) for a plain assignment whose
    #     ``left`` field is the write target (Python ``assignment``; TS/JS
    #     ``assignment_expression``).
    #   * ``augmented_assign_kinds`` — compound-assignment node type(s)
    #     (``x += 1``) whose target is BOTH read and written.
    #   * ``local_decl_kinds`` — node type(s) that introduce a fresh local
    #     binding distinct from assignment (Go ``short_var_declaration``,
    #     Rust ``let_declaration``). Empty for languages such as Python where
    #     assignment is the only binding form; the dialect handles the
    #     remaining Python def sites (``for`` target, ``with ... as``, walrus,
    #     comprehension target) structurally.
    assignment_kinds: frozenset[str] = frozenset()
    augmented_assign_kinds: frozenset[str] = frozenset()
    local_decl_kinds: frozenset[str] = frozenset()

    # ------------------------------------------------------------------
    # Dataflow control-flow grammar (CFG builder + Extract Method slicer).
    # These name the structured-statement node kinds the language-agnostic
    # CFG builder (``dataflow/cfg.py``) and the slicer (``dataflow/slice.py``)
    # branch on, so the structural pass needs no per-language ``if`` chain.
    # All default to empty: a language that maps none builds a degenerate
    # (straight-line) CFG and so produces no Extract Method signal -- the same
    # precision-first "no signal" default the def/use dialect uses. They sit on
    # the node-map (next to ``branch_kinds`` / ``loop_kinds`` / ``try_kinds``,
    # which already drive the CFG) rather than on the ``DefUseDialect`` so the
    # CFG builder keeps taking only an ``lmap`` -- additive and registry-
    # dispatched exactly like the control-flow kinds above it.
    #
    #   * ``if_kinds`` -- the *statement-level* conditional node(s) that open a
    #     CFG branch (Python ``if_statement``; Rust ``if_expression``). Narrower
    #     than ``branch_kinds``, which also carries expression-level conditionals
    #     (ternary / ``conditional_expression``) that are NOT block boundaries.
    #   * ``block_kinds`` -- statement-container node(s) whose named children are
    #     a flat statement sequence (Python/Go/Java ``block``; TS
    #     ``statement_block``; Go additionally nests a ``statement_list`` inside
    #     its ``block``, so it maps both and the builder unwraps the wrapper).
    #   * ``return_kinds`` / ``raise_kinds`` / ``break_kinds`` /
    #     ``continue_kinds`` -- the jump statements. ``return`` / ``raise``
    #     (``throw``) edge to the function exit; ``break`` / ``continue`` edge to
    #     the enclosing loop's exit / header. A language that omits one simply
    #     records that statement as a plain straight-line node (no special edge).
    if_kinds: frozenset[str] = frozenset()
    block_kinds: frozenset[str] = frozenset()
    return_kinds: frozenset[str] = frozenset()
    raise_kinds: frozenset[str] = frozenset()
    break_kinds: frozenset[str] = frozenset()
    continue_kinds: frozenset[str] = frozenset()
    #   * ``goto_kinds`` -- ``goto``. The flow graph edges it to the block its
    #     label (``label_kinds``) starts. The slicer refuses a span holding a
    #     ``goto`` or, in a language with one, a label, as it does a
    #     ``break``: a helper cannot jump to a label left in its caller, nor
    #     be jumped into.
    goto_kinds: frozenset[str] = frozenset()
    with_kinds: frozenset[str] = frozenset()
    #   * ``yield_kinds`` -- a generator's ``yield``. Not a CFG jump (the
    #     function resumes after it), but it hands a value to the caller, so a
    #     helper lifted around it would yield into nothing: the slicer refuses
    #     a span holding one.
    #   * ``exit_macro_kinds`` / ``exit_macro_names`` -- macro invocation
    #     node(s) and the macros among them whose expansion returns from the
    #     function (Rust ``anyhow::bail!``), matched by the macro's last name
    #     segment. The slicer treats them as jumps for the same reason. A user
    #     macro of the same name that does not exit only hides a span.
    yield_kinds: frozenset[str] = frozenset()
    #   * ``lambda_exit_kinds`` -- exit kinds that, written inside a lambda,
    #     leave the *enclosing function*, not the lambda (Scala ``return`` in
    #     ``xs.foreach(x => return x)`` unwinds the surrounding ``def``). A
    #     lambda's own jumps are otherwise its own, so without this a span
    #     holding such a lambda looks liftable and the helper would return from
    #     itself. The slicer counts a hit as a jump, looking through lambda
    #     bodies only and stopping at ``function_kinds`` (a ``return`` in a
    #     nested ``def`` is that def's own). Empty for languages whose lambda
    #     ``return`` is local to the lambda.
    lambda_exit_kinds: frozenset[str] = frozenset()
    #   * ``await_kinds`` -- tokens that suspend the function (Python ``await`` /
    #     ``async with`` / ``async for``, TS/JS ``await`` / ``for await``, Rust
    #     ``.await``, C++ ``co_await``). Matched on the anonymous keyword token,
    #     which every form carries. A span holding one lifts into a helper that
    #     must itself be async, with its call site awaited.
    #   * ``await_scope_kinds`` -- nodes that own the awaits inside them (Rust
    #     ``async { }``): awaiting there suspends the block's future, not the
    #     function, so the await scan stops at them. Nested functions and
    #     lambdas (async closures among them) are skipped already.
    await_kinds: frozenset[str] = frozenset()
    await_scope_kinds: frozenset[str] = frozenset()
    exit_macro_kinds: frozenset[str] = frozenset()
    exit_macro_names: frozenset[str] = frozenset()
    #   * ``scoped_resource_decl_kinds`` / ``scoped_resource_decl_tokens`` --
    #     a declaration whose resource the enclosing block disposes at its end
    #     (C# ``using var``: a ``local_declaration_statement`` carrying a
    #     ``using`` token). A helper holding one disposes it when the helper
    #     returns, so the slicer refuses a span that holds one unless the span
    #     runs to the end of the block. Block-scoped forms (``using (...) { }``,
    #     ``with``, try-with-resources) need no entry: a span holds them whole.
    scoped_resource_decl_kinds: frozenset[str] = frozenset()
    scoped_resource_decl_tokens: frozenset[str] = frozenset()
    #   * ``statement_wrapper_kinds`` -- statement node(s) that merely wrap the
    #     node the CFG builder should classify, as their last named child.
    #     Expression-oriented grammars need this: tree-sitter-rust parses every
    #     statement-position control-flow expression (``for`` / ``if`` /
    #     ``return`` / ``break``) inside an ``expression_statement``, so without
    #     unwrapping the builder would see one opaque statement and produce a
    #     straight-line CFG. A nonempty set is therefore also the slicer's
    #     expression-oriented-language marker: it then refuses spans ending on a
    #     block's tail expression (the implicit value an extraction would
    #     silently drop), so only truly expression-oriented grammars may map it.
    statement_wrapper_kinds: frozenset[str] = frozenset()
    #   * ``label_kinds`` -- a labelled statement (``outer: for ...``), its
    #     label the first named child and the statement it labels the last
    #     (PHP's ``named_label_statement`` holds only the label). The CFG
    #     builder classifies the labelled statement, so a labelled loop is a
    #     loop and its header binds its variable, and ``break outer`` /
    #     ``continue outer`` / ``goto`` land where the label says.
    label_kinds: frozenset[str] = frozenset()
    #   * ``single_statement_bodies`` -- a loop, branch or ``with`` body may be
    #     one bare statement rather than a container (Pascal's ``for I := 1 to N
    #     do X := X + I;``), so a body outside ``block_kinds`` is that statement,
    #     not a list of its children. Its branches are the ``then`` / ``else``
    #     fields.
    #   * ``structure_token_kinds`` -- named keyword nodes a container holds
    #     beside its statements (Pascal's ``kBegin`` / ``kEnd``), never statements.
    single_statement_bodies: bool = False
    structure_token_kinds: frozenset[str] = frozenset()
    #   * ``value_passthrough_kinds`` -- nodes a block's value flows through
    #     unchanged on its way out (Rust ``if`` / ``else`` / ``match`` arms), so
    #     the slicer can tell whether an unterminated tail statement's value is
    #     consumed. Only meaningful with ``statement_wrapper_kinds``.
    value_passthrough_kinds: frozenset[str] = frozenset()

    # -- Decorators / annotations (mock-saturation pass) ---------------------
    #   * ``decorator_kinds`` -- the node a single ``@thing`` is parsed as.
    #   * ``decorated_definition_kinds`` -- the wrapper node HOLDING them when
    #     the grammar puts them outside the function node, as Python does.
    #     Grammars that keep them inside map the first alone.
    # Both empty (the default) means no decorator signal.
    decorator_kinds: frozenset[str] = frozenset()
    decorated_definition_kinds: frozenset[str] = frozenset()

    # -- Signature ownership (``primitive_obsession``, ``signature.py``) -----
    # All empty by default: a language with no row has no constructor beyond a
    # function named like its type, nothing fixes its signatures, and no
    # parameter counts as a scalar, so a typed signature there never fires.
    #   * ``ctor_kinds`` / ``ctor_names`` -- a constructor by node or by name.
    #     ``ctor_name_pattern`` -- a constructor by naming convention (Go
    #     ``NewServer``, Rust ``from_parts``), matched against the whole name.
    #   * ``fixed_signature_markers`` -- modifier, annotation, attribute or
    #     decorator words saying the parameter list belongs to another
    #     declaration: an override, a native or generated binding, a
    #     data-driven test whose arguments the runner supplies.
    #   * ``bound_param_markers`` -- annotation words on one parameter saying
    #     a framework fills it from the request route or the data format
    #     (``@PathVariable``), so the route, not a caller, chose it. Object
    #     binders (``@RequestBody``) stay out: that parameter is the value object.
    #   * ``explicit_impl_kinds`` / ``trait_impl_kinds`` -- an explicit
    #     interface implementation on the member, an enclosing trait impl.
    #   * ``fixed_abi_kinds`` -- an enclosing block whose linkage fixes the
    #     parameter lists inside it (C++ ``extern "C"``).
    #   * ``supertype_clause_kinds`` -- the clauses of a type declaration
    #     naming what it extends or implements, for a language that implements
    #     a requirement with no override keyword. A method a supertype in the
    #     same file declares too is that supertype's signature.
    #   * ``public_api_modifiers`` / ``public_api_type_kinds`` -- a member
    #     carrying one of these, inside types that all carry one too, is
    #     published API. Only for a language with an assembly-internal level
    #     (C# ``internal``), where ``public`` is a deliberate export; Java's
    #     ``public`` is how one package reaches another and says nothing.
    #   * ``scalar_type_names`` -- scalar and string type names, matched per
    #     word once qualifiers, pointers, nullability and brackets are gone.
    ctor_kinds: frozenset[str] = frozenset()
    ctor_names: frozenset[str] = frozenset()
    ctor_name_pattern: re.Pattern[str] | None = None
    fixed_signature_markers: frozenset[str] = frozenset()
    bound_param_markers: frozenset[str] = frozenset()
    explicit_impl_kinds: frozenset[str] = frozenset()
    trait_impl_kinds: frozenset[str] = frozenset()
    fixed_abi_kinds: frozenset[str] = frozenset()
    public_api_modifiers: frozenset[str] = frozenset()
    public_api_type_kinds: frozenset[str] = frozenset()
    scalar_type_names: frozenset[str] = frozenset()
    supertype_clause_kinds: frozenset[str] = frozenset()

    # -- Grammar misreads ----------------------------------------------------
    #   * ``misread_scope`` -- truthy for a ``function_kinds`` node that is
    #     really a namespace or type the grammar misread (C/C++: a macro line
    #     before ``namespace x {``). Such a node is a container: its members
    #     are walked, it is never scored. None means no such misread. Checked
    #     where a scope could be taken for a function (function collection,
    #     class bodies, perf naming); passes that only run inside a collected
    #     function's body never meet one.
    misread_scope: Callable[[Node], object] | None = None
    #   * ``bodyless`` -- truthy for a ``function_kinds`` node that declares a
    #     signature with no body (abstract, interface, extern). It is no unit
    #     and no class method. None means every such node has a body.
    bodyless: Callable[[Node], object] | None = None

    # -- Local bindings ------------------------------------------------------
    #   * ``local_value`` -- truthy for a ``function_kinds`` node that binds a
    #     value and not a function (F#: ``let v = ...`` shares its node type
    #     with ``let f x = ...``). Such a node is no unit and no class method,
    #     at module level, in a type or inside a function. None means every
    #     function-kind node is a function.
    local_value: Callable[[Node], object] | None = None

    # -- Extra function units ------------------------------------------------
    #   * ``extra_unit_kinds`` / ``extra_unit_name`` -- block/call node types
    #     that are NOT in ``function_kinds`` or ``lambda_kinds`` (because most
    #     occurrences roll up into the enclosing function, like Ruby ``do_block``
    #     / ``block``), yet name a function unit when ``extra_unit_name``
    #     returns a method name (Ruby ``define_method(:name) do ... end``).
    extra_unit_kinds: frozenset[str] = frozenset()
    extra_unit_name: Callable[[Node], str | None] | None = None

    # -- Call-node grammars (Elixir) -------------------------------------------
    # tree-sitter-elixir gives ``defmodule``, ``def``, ``case``, ``cond`` and an
    # ordinary call the same ``call`` node, told apart only by the target
    # identifier's text, which a set of node types cannot express. These text
    # sets gate the shared ``call`` type into each role; empty everywhere
    # else, where the node type alone decides.
    #   * ``branch`` -- one-construct decision points (``if``, ``with``),
    #     ``loop`` the comprehensions, ``switch`` the dispatch roots whose arms
    #     (Elixir ``stab_clause``) are counted through ``case_kinds``.
    function_target_texts: frozenset[str] = frozenset()
    class_target_texts: frozenset[str] = frozenset()
    branch_target_texts: frozenset[str] = frozenset()
    loop_target_texts: frozenset[str] = frozenset()
    switch_target_texts: frozenset[str] = frozenset()
    #   * ``arms_are_decisions`` -- every arm of a ``switch_target_texts`` call
    #     counts one point, a pattern match like Python's ``match`` rather than
    #     a table of values: an Elixir ``case`` clause is as much a path as a
    #     ``def`` clause is.
    arms_are_decisions: bool = False
    #   * ``clause_group_kinds`` -- nodes whose ``case_kinds`` children are the
    #     clauses of one function (Elixir ``fn``). The first clause is the base
    #     path and counts nothing; each further clause is a decision.
    clause_group_kinds: frozenset[str] = frozenset()
    #   * ``inline_decisions`` -- for a ``branch``/``loop`` call, the decision
    #     points written in its head beyond the one the construct itself
    #     counts: each further refutable ``<-`` step of an Elixir ``with`` and
    #     each ``for`` filter. They are flat, like Python's comprehension
    #     ``if_clause``. None means the construct is one decision.
    inline_decisions: Callable[[Node], int] | None = None
    #   * ``group_clauses_by_name`` -- a ``name/arity`` written as several
    #     clauses is one unit: the walker merges the rows its clauses produce
    #     (``complexity/clauses.py``).
    group_clauses_by_name: bool = False
    #   * ``doc_attributes`` -- ``@doc`` / ``@moduledoc`` / ``@typedoc`` hold
    #     documentation, which NLOC leaves out like a docstring.
    doc_attributes: bool = False

    # -- Early-exit guards (``complexity/dispatch.py``) -----------------------
    #   * ``plain_guard_kinds`` -- conditionals that, with one condition, no
    #     ``else`` and a body that only leaves (``if (!buf) return -1;``, Ruby
    #     ``return x if done``, Swift ``guard ok else { return }``), are a
    #     precondition check. Three or more back to back count once in the
    #     judged CCN.
    #     Empty: only error guards count (Go ``if err != nil``, C ``goto``).
    plain_guard_kinds: frozenset[str] = frozenset()

    # -- Word operators ------------------------------------------------------
    #   * ``logical_operator`` -- truthy for a node that matched
    #     ``boolean_operator_kinds`` / ``boolean_operator_text_kinds`` and
    #     really joins two conditions. A word operator can be something else: a
    #     ScalaTest matcher or Spark ``Column`` method (``be > 1 and be < 5``),
    #     Pascal bitwise ``Flags and $FF``. None means every match is logic.
    logical_operator: Callable[[Node], object] | None = None

    # -- Command-named control flow ------------------------------------------
    #   * ``command_kind`` -- for a grammar that parses some control flow as a
    #     generic command (Tcl ``for`` / ``switch`` and its arms), the node kind
    #     such a node stands for: a name in ``loop_kinds``, ``switch_kinds`` or
    #     ``case_kinds``. None (or a None result) means the node type says it all.
    #   * ``case_children`` -- the arms of a ``switch_kinds`` node whose grammar
    #     nests them deeper than ``_collect_case_children`` looks.
    command_kind: Callable[[Node], str | None] | None = None
    case_children: Callable[[Node], list[Node]] | None = None

    @cached_property
    def call_roles(self) -> dict[str, str]:
        """Target text to the control-flow role it gives a ``call`` node.

        One lookup classifies a call for the CCN walk, which meets every call
        in a function body, instead of one per role.
        """
        roles: dict[str, str] = {}
        for role, texts in (
            ("branch", self.branch_target_texts),
            ("loop", self.loop_target_texts),
            ("switch", self.switch_target_texts),
        ):
            roles.update(dict.fromkeys(texts, role))
        return roles



# Scalar type names C and C++ share, Win32's typedefs included because C/C++ on
# Windows spells ints and strings that way.
_C_SCALARS = frozenset(
    {
        "char", "short", "int", "long", "float", "double", "signed", "unsigned", "bool",
        "_Bool", "wchar_t", "char8_t", "char16_t", "char32_t", "size_t", "ssize_t",
        "ptrdiff_t", "intptr_t", "uintptr_t", "int8_t", "int16_t", "int32_t", "int64_t",
        "uint8_t", "uint16_t", "uint32_t", "uint64_t", "BOOL", "BYTE", "WORD", "DWORD", "UINT",
        "ULONG", "LONG", "INT", "WCHAR", "LPCWSTR", "LPWSTR", "LPCSTR", "LPSTR", "PCWSTR",
        "PWSTR",
    }
)

#: Python bases that add no members a method could use by ``self``.
_PY_MEMBERLESS_BASES = frozenset({"object", "ABC", "Protocol", "Generic", "NamedTuple", "TypedDict"})


def _python_extends_class(node: Node) -> bool:
    """Python: a base in the ``class A(B)`` list other than ``object``, an ABC
    marker or a typing form (``metaclass=`` and other keywords do not count)."""
    bases = node.child_by_field_name("superclasses")
    if bases is None:
        return False
    for base in bases.named_children:
        if base.type == "keyword_argument":
            continue
        name = base.text.decode("utf-8", "replace").split("[", 1)[0].rsplit(".", 1)[-1]
        if name not in _PY_MEMBERLESS_BASES:
            return True
    return False


def _cpp_extends_class(node: Node) -> bool:
    """C++: a ``base_class_clause`` (``class A : public B``)."""
    return any(c.type == "base_class_clause" for c in node.children)


_PY = LanguageNodeMap(
    ctor_names=frozenset({"__init__"}),
    extends_class=_python_extends_class,
    # Click and Typer (``@cli.command()``, ``@click.option(...)``): the
    # parameters mirror the command's CLI options.
    fixed_signature_markers=frozenset({"override", "command", "group", "option", "argument"}),
    # FastAPI fills a parameter whose default or ``Annotated`` type calls one
    # of these. Read by callee name only, so a ``pathlib.Path(...)`` default
    # counts too; the cost is one missed finding, never a false one.
    bound_param_markers=frozenset(
        {"Query", "Depends", "Path", "Header", "Body", "Form", "Cookie", "File", "Security"}
    ),
    scalar_type_names=frozenset({"str", "int", "float", "bool", "bytes"}),
    function_kinds=frozenset({"function_definition", "async_function_definition"}),
    lambda_kinds=frozenset({"lambda"}),
    # ``if_clause`` is a comprehension filter (``[x for x in xs if a if b]``);
    # each filter is an independent branch point, so it belongs with the other
    # branch kinds. The comprehension ``for`` (``for_in_clause``) is a generator,
    # not a decision, so it is intentionally left out.
    branch_kinds=frozenset({"if_statement", "elif_clause", "conditional_expression", "if_clause"}),
    # A conditional-expression chain (``1 if a else 2 if b else 3``) reads like
    # an ``elif`` dispatch: each else-arm chooses rather than nests. The grammar
    # names no branch fields, so the arm is found positionally.
    flat_ternary_kinds=frozenset({"conditional_expression"}),
    ternary_arms_positional=True,
    loop_kinds=frozenset({"for_statement", "while_statement"}),
    foreach_kinds=frozenset({"for_statement"}),
    try_kinds=frozenset({"try_statement"}),
    catch_kinds=frozenset({"except_clause"}),
    switch_kinds=frozenset({"match_statement"}),
    case_kinds=frozenset({"case_clause"}),
    boolean_operator_kinds=frozenset({"boolean_operator"}),
    class_kinds=frozenset({"class_definition"}),
    self_identifiers=frozenset({"self", "cls"}),
    member_access_kinds=frozenset({"attribute"}),
    # ``assert x == y`` is a bare statement; ``self.assertEqual(...)`` is a
    # call.
    assert_kinds=frozenset({"assert_statement"}),
    assert_call_kinds=frozenset({"call"}),
    call_kinds=frozenset({"call"}),
    async_function_kinds=frozenset({"async_function_definition"}),
    assignment_kinds=frozenset({"assignment"}),
    augmented_assign_kinds=frozenset({"augmented_assignment"}),
    if_kinds=frozenset({"if_statement"}),
    plain_guard_kinds=frozenset({"if_statement"}),
    block_kinds=frozenset({"block"}),
    return_kinds=frozenset({"return_statement"}),
    raise_kinds=frozenset({"raise_statement"}),
    break_kinds=frozenset({"break_statement"}),
    continue_kinds=frozenset({"continue_statement"}),
    with_kinds=frozenset({"with_statement"}),
    yield_kinds=frozenset({"yield"}),
    # ``async`` marks ``async with`` / ``async for`` (and the comprehension
    # form); a nested ``async def`` is a scope the slicer never enters.
    await_kinds=frozenset({"await", "async"}),
    decorator_kinds=frozenset({"decorator"}),
    decorated_definition_kinds=frozenset({"decorated_definition"}),
)

def _has_child(node: Node, kind: str) -> bool:
    return any(c.type == kind for c in node.children)


def _jvm_extends_class(node: Node) -> bool:
    """Java and Apex: a ``superclass`` clause (``extends B``)."""
    return _has_child(node, "superclass")


def _ecma_extends_class(node: Node) -> bool:
    """TypeScript ``extends_clause`` or JavaScript ``extends`` in ``class_heritage``."""
    return any(
        _has_child(h, "extends_clause") or _has_child(h, "extends")
        for h in node.children
        if h.type == "class_heritage"
    )


#: The .NET naming convention for an interface (``IRepository<T>``). C# lists a
#: base class and its interfaces in one ``base_list``, so the name is the tell.
#: ``IOBase`` reads as a class: when in doubt the class keeps no split.
_DOTNET_INTERFACE_NAME = re.compile(r"I[A-Z][a-z]")


def _csharp_type_name(node: Node) -> str:
    """The bare name a C# type node spells: ``N.Outer<int>.IFoo`` is ``IFoo``."""
    if node.type == "qualified_name" and node.named_children:
        return _csharp_type_name(node.named_children[-1])
    if node.type == "generic_name" and node.named_children:
        return _csharp_type_name(node.named_children[0])
    return (node.text or b"").decode("utf-8", "replace").lstrip("@")


def _csharp_extends_class(node: Node) -> bool:
    """A record's ``: Base(x)``, or a ``base_list`` entry not named like an
    interface. A struct inherits no class."""
    if node.type == "struct_declaration" or _has_child(node, "struct"):
        return False
    bases = [
        b
        for c in node.children
        if c.type == "base_list"
        for b in c.named_children
        if b.type != "comment"
    ]
    if any(b.type == "primary_constructor_base_type" for b in bases):
        return True
    return any(not _DOTNET_INTERFACE_NAME.match(_csharp_type_name(b)) for b in bases)


def _kotlin_extends_class(node: Node) -> bool:
    """A delegation specifier that calls a constructor (``: Base()``), or a
    secondary constructor that delegates to ``super(...)``."""
    if any(
        _has_child(spec, "constructor_invocation")
        for c in node.children
        if c.type == "delegation_specifiers"
        for spec in c.children
    ):
        return True
    return any(
        call.type == "constructor_delegation_call" and _has_child(call, "super")
        for body in node.children
        if body.type == "class_body"
        for member in body.children
        if member.type == "secondary_constructor"
        for call in member.children
    )


# A labelled statement in the C-family, Java, TS / JS and Go grammars.
_LABEL_KINDS = frozenset({"labeled_statement"})
_GOTO_KINDS = frozenset({"goto_statement"})

_TS = LanguageNodeMap(
    extends_class=_ecma_extends_class,
    ctor_names=frozenset({"constructor"}),
    fixed_signature_markers=frozenset({"override"}),
    scalar_type_names=frozenset({"string", "number", "boolean", "bigint"}),
    function_kinds=frozenset(
        {
            "function_declaration",
            "method_definition",
            "function_expression",
            "generator_function_declaration",
            "generator_function",
        }
    ),
    lambda_kinds=frozenset({"arrow_function"}),
    branch_kinds=frozenset({"if_statement", "ternary_expression"}),
    flat_ternary_kinds=frozenset({"ternary_expression"}),
    loop_kinds=frozenset(
        {
            "for_statement",
            "for_in_statement",
            "for_of_statement",
            "while_statement",
            "do_statement",
        }
    ),
    foreach_kinds=frozenset({"for_in_statement", "for_of_statement"}),
    try_kinds=frozenset({"try_statement"}),
    catch_kinds=frozenset({"catch_clause"}),
    switch_kinds=frozenset({"switch_statement"}),
    case_kinds=frozenset({"switch_case", "switch_default"}),
    boolean_operator_kinds=frozenset(),
    boolean_operator_text_kinds=frozenset({"binary_expression"}),
    class_kinds=frozenset({"class_declaration", "class", "abstract_class_declaration"}),
    self_identifiers=frozenset({"this"}),
    member_access_kinds=frozenset({"member_expression"}),
    # ``expect(x).toBe(y)`` / ``assert.equal(...)`` — best-effort: any call
    # whose callee chain mentions ``expect`` / ``assert*``.
    assert_call_kinds=frozenset({"call_expression"}),
    call_kinds=frozenset({"call_expression"}),
    # TS/JS async is a modifier token, not a distinct node type; the walker
    # sniffs the ``async`` child token instead, so this stays empty.
    async_function_kinds=frozenset(),
    # ``x = ...`` is an ``assignment_expression``; ``x += ...`` a dedicated
    # ``augmented_assignment_expression``. ``let`` / ``const`` declare via
    # ``lexical_declaration``, ``var`` via ``variable_declaration`` (both nest a
    # ``variable_declarator``); the dialect reads their ``name`` binding.
    assignment_kinds=frozenset({"assignment_expression"}),
    augmented_assign_kinds=frozenset({"augmented_assignment_expression"}),
    local_decl_kinds=frozenset({"lexical_declaration", "variable_declaration"}),
    if_kinds=frozenset({"if_statement"}),
    plain_guard_kinds=frozenset({"if_statement"}),
    block_kinds=frozenset({"statement_block"}),
    return_kinds=frozenset({"return_statement"}),
    raise_kinds=frozenset({"throw_statement"}),
    break_kinds=frozenset({"break_statement"}),
    continue_kinds=frozenset({"continue_statement"}),
    label_kinds=_LABEL_KINDS,
    yield_kinds=frozenset({"yield_expression"}),
    await_kinds=frozenset({"await"}),
)

_JS = _TS  # identical control-flow nodes; tree-sitter-javascript shares shape.

_GO = LanguageNodeMap(
    ctor_name_pattern=re.compile(r"New(?:[A-Z]\w*)?"),
    scalar_type_names=frozenset(
        {
            "string", "bool", "byte", "rune", "int", "int8", "int16", "int32", "int64",
            "uint", "uint8", "uint16", "uint32", "uint64", "uintptr", "float32", "float64",
        }
    ),
    function_kinds=frozenset({"function_declaration", "method_declaration"}),
    lambda_kinds=frozenset({"func_literal"}),
    branch_kinds=frozenset({"if_statement"}),
    loop_kinds=frozenset({"for_statement"}),
    try_kinds=frozenset(),
    catch_kinds=frozenset(),
    switch_kinds=frozenset(
        {"expression_switch_statement", "type_switch_statement", "select_statement"}
    ),
    case_kinds=frozenset({"expression_case", "type_case", "default_case", "communication_case"}),
    boolean_operator_kinds=frozenset(),
    boolean_operator_text_kinds=frozenset({"binary_expression"}),
    # No class-level fields: Go methods attach to a type via an external
    # receiver (``func (r T) m()``) rather than nesting in a class body,
    # so there is no single node that groups a type's methods. Left for a
    # future receiver-aware grouping pass; until then Go emits no classes.
    # ``assert.Equal(t, ...)`` (testify) — best-effort call detection.
    assert_call_kinds=frozenset({"call_expression"}),
    call_kinds=frozenset({"call_expression"}),
    # ``x = ...`` and ``x += ...`` are both ``assignment_statement`` (the dialect
    # tells them apart by the operator token), so the augmented set stays empty.
    # ``:=`` is a ``short_var_declaration``; ``var x = ...`` a ``var_declaration``
    # (nesting ``var_spec``) -- both introduce fresh locals.
    assignment_kinds=frozenset({"assignment_statement"}),
    local_decl_kinds=frozenset({"short_var_declaration", "var_declaration"}),
    if_kinds=frozenset({"if_statement"}),
    # A Go ``block`` wraps its statements in a ``statement_list`` child; both are
    # mapped so the CFG builder unwraps the wrapper to reach the statements.
    block_kinds=frozenset({"block", "statement_list"}),
    return_kinds=frozenset({"return_statement"}),
    # Go has no exceptions (``panic`` is an ordinary call), so no raise kind.
    break_kinds=frozenset({"break_statement"}),
    continue_kinds=frozenset({"continue_statement"}),
    label_kinds=_LABEL_KINDS,
    goto_kinds=_GOTO_KINDS,
)

# Spring MVC, JAX-RS, MaxMind and Jackson creator parameter bindings.
_JVM_BOUND_PARAM_MARKERS = frozenset(
    {
        "PathVariable", "RequestParam", "RequestHeader", "CookieValue", "MatrixVariable", "RequestPart",
        "PathParam", "QueryParam", "HeaderParam", "CookieParam", "FormParam", "MatrixParam",
        "MaxMindDbParameter", "JsonProperty",
    }
)

def _no_body_field(node: Node) -> object:
    """Java, C#, PHP and Apex: an abstract, interface or extern member ends in
    ``;`` with no ``body`` field."""
    return node.child_by_field_name("body") is None


_JAVA = LanguageNodeMap(
    extends_class=_jvm_extends_class,
    bodyless=_no_body_field,
    ctor_kinds=frozenset({"constructor_declaration"}),
    # Dagger ``@Provides`` and Spring ``@Bean``: the container calls the
    # method and fills every parameter.
    fixed_signature_markers=frozenset({"Override", "Provides", "Bean"}),
    bound_param_markers=_JVM_BOUND_PARAM_MARKERS,
    scalar_type_names=frozenset({"boolean", "byte", "short", "int", "long", "float", "double", "char", "String", "Boolean", "Byte", "Short", "Integer", "Long", "Float", "Double", "Character"}),
    function_kinds=frozenset({"method_declaration", "constructor_declaration"}),
    lambda_kinds=frozenset({"lambda_expression"}),
    branch_kinds=frozenset({"if_statement", "ternary_expression"}),
    flat_ternary_kinds=frozenset({"ternary_expression"}),
    loop_kinds=frozenset(
        {
            "for_statement",
            "enhanced_for_statement",
            "while_statement",
            "do_statement",
        }
    ),
    foreach_kinds=frozenset({"enhanced_for_statement"}),
    try_kinds=frozenset({"try_statement", "try_with_resources_statement"}),
    catch_kinds=frozenset({"catch_clause"}),
    switch_kinds=frozenset({"switch_expression", "switch_statement"}),
    case_kinds=frozenset({"switch_block_statement_group", "switch_rule"}),
    # A switch-rule ``yield t;`` parses as ``yield_statement`` (tree-sitter-java).
    yield_kinds=frozenset({"yield_statement"}),
    boolean_operator_kinds=frozenset(),
    boolean_operator_text_kinds=frozenset({"binary_expression"}),
    class_kinds=frozenset({"class_declaration"}),
    self_identifiers=frozenset({"this"}),
    # ``field_access`` covers ``this.field``; ``method_invocation`` covers
    # ``this.foo()`` (its ``name`` field is the called method).
    member_access_kinds=frozenset({"field_access", "method_invocation"}),
    field_decl_kinds=frozenset({"field_declaration"}),
    binding_kinds=frozenset(
        {
            "variable_declarator",
            "formal_parameter",
            "spread_parameter",
            "catch_formal_parameter",
            "enhanced_for_statement",
            "lambda_expression",
            "inferred_parameters",
            "resource",
            "instanceof_expression",
            "type_pattern",
        }
    ),
    identifier_kinds=frozenset({"identifier"}),
    nested_type_kinds=frozenset(
        {
            "enum_declaration",
            "record_declaration",
            "interface_declaration",
            "annotation_type_declaration",
        }
    ),
    # ``assert x`` (JUnit ``assert`` keyword) + ``assertEquals(...)`` calls.
    assert_kinds=frozenset({"assert_statement"}),
    assert_call_kinds=frozenset({"method_invocation"}),
    # The perf pass needs both forms: ``repo.find()`` (method_invocation) and
    # ``new FileInputStream()`` (object_creation_expression).
    call_kinds=frozenset({"method_invocation", "object_creation_expression"}),
    # ``x = ...`` and ``x += ...`` are both ``assignment_expression`` (the
    # dialect tells them apart by the operator token, as in Go), so the
    # augmented set stays empty. ``int x = 1, y = 2;`` is a
    # ``local_variable_declaration`` nesting one ``variable_declarator`` per
    # bound name.
    assignment_kinds=frozenset({"assignment_expression"}),
    local_decl_kinds=frozenset({"local_variable_declaration"}),
    if_kinds=frozenset({"if_statement"}),
    plain_guard_kinds=frozenset({"if_statement"}),
    block_kinds=frozenset({"block"}),
    return_kinds=frozenset({"return_statement"}),
    raise_kinds=frozenset({"throw_statement"}),
    break_kinds=frozenset({"break_statement"}),
    continue_kinds=frozenset({"continue_statement"}),
    label_kinds=_LABEL_KINDS,
)


def _apex_auto_property(node: Node) -> object:
    """``{ get; set; }``: an accessor list with no accessor body declares state,
    not code, so it is walked like a container and never scored."""
    return node.type == "accessor_list" and not any(
        c.child_by_field_name("body") is not None for c in node.named_children
    )


# Apex is Java-shaped. A trigger is a unit, and so is a property whose get/set
# holds code (one unit per property); inline SOQL/SOSL and DML join ``call_kinds``.
_APEX = LanguageNodeMap(
    extends_class=_jvm_extends_class,
    ctor_kinds=frozenset({"constructor_declaration"}),
    fixed_signature_markers=frozenset({"override"}),
    function_kinds=frozenset(
        {"method_declaration", "constructor_declaration", "trigger_declaration", "accessor_list"}
    ),
    misread_scope=_apex_auto_property,
    bodyless=lambda node: node.type == "method_declaration" and _no_body_field(node),
    lambda_kinds=frozenset(),
    branch_kinds=frozenset({"if_statement", "ternary_expression"}),
    loop_kinds=frozenset(
        {"for_statement", "enhanced_for_statement", "while_statement", "do_statement"}
    ),
    foreach_kinds=frozenset({"enhanced_for_statement"}),
    try_kinds=frozenset({"try_statement"}),
    catch_kinds=frozenset({"catch_clause"}),
    switch_kinds=frozenset({"switch_expression"}),
    case_kinds=frozenset({"switch_rule"}),
    boolean_operator_kinds=frozenset(),
    boolean_operator_text_kinds=frozenset({"binary_expression"}),
    class_kinds=frozenset({"class_declaration"}),
    self_identifiers=frozenset({"this"}),
    member_access_kinds=frozenset({"field_access", "method_invocation"}),
    # A property is a ``field_declaration`` carrying an ``accessor_list``.
    field_decl_kinds=frozenset({"field_declaration"}),
    # A catch parameter is a ``formal_parameter`` too.
    binding_kinds=frozenset({"variable_declarator", "formal_parameter", "enhanced_for_statement"}),
    identifier_kinds=frozenset({"identifier"}),
    nested_type_kinds=frozenset({"enum_declaration", "interface_declaration"}),
    # ``Assert.*`` forms assertion runs; ``System.assert*`` counts but joins none.
    assert_call_kinds=frozenset({"method_invocation"}),
    call_kinds=frozenset(
        {"method_invocation", "object_creation_expression", "query_expression", "dml_expression"}
    ),
    # Dataflow (Extract Method): Java's statement shapes.
    assignment_kinds=frozenset({"assignment_expression"}),
    local_decl_kinds=frozenset({"local_variable_declaration"}),
    if_kinds=frozenset({"if_statement"}),
    block_kinds=frozenset({"block"}),
    return_kinds=frozenset({"return_statement"}),
    raise_kinds=frozenset({"throw_statement"}),
    break_kinds=frozenset({"break_statement"}),
    continue_kinds=frozenset({"continue_statement"}),
    # ``System.runAs(u) { }`` always runs its block once, like Python's ``with``.
    with_kinds=frozenset({"run_as_statement"}),
)

_RUST = LanguageNodeMap(
    ctor_name_pattern=re.compile(r"new|from_\w+"),
    trait_impl_kinds=frozenset({"impl_item"}),
    scalar_type_names=frozenset(
        {
            "i8", "i16", "i32", "i64", "i128", "isize", "u8", "u16", "u32", "u64", "u128",
            "usize", "f32", "f64", "bool", "char", "str", "String",
        }
    ),
    function_kinds=frozenset({"function_item"}),
    lambda_kinds=frozenset({"closure_expression"}),
    branch_kinds=frozenset({"if_expression", "if_let_expression"}),
    loop_kinds=frozenset(
        {"for_expression", "while_expression", "while_let_expression", "loop_expression"}
    ),
    foreach_kinds=frozenset({"for_expression"}),
    try_kinds=frozenset(),
    catch_kinds=frozenset(),
    switch_kinds=frozenset({"match_expression"}),
    case_kinds=frozenset({"match_arm"}),
    boolean_operator_kinds=frozenset(),
    boolean_operator_text_kinds=frozenset({"binary_expression"}),
    # Methods live in an ``impl`` block, not the ``struct`` itself; each
    # impl block is its own cohesion unit (a type with several impl blocks
    # yields several ``ClassComplexity`` rows). ``field_expression`` covers
    # both ``self.field`` and ``self.method()`` (the latter nests a
    # field_expression inside a call_expression).
    class_kinds=frozenset({"impl_item"}),
    self_identifiers=frozenset({"self"}),
    member_access_kinds=frozenset({"field_expression"}),
    # Builders, accessor types and enums are one field per method by design.
    cohesion_counts_state_only=True,
    # ``assert!`` / ``assert_eq!`` / ``assert_ne!`` are macro invocations.
    assert_call_kinds=frozenset({"macro_invocation"}),
    # The perf pass: both ``foo()`` and method/scoped calls (``x.fetch_all()`` /
    # ``std::fs::read()``) parse as ``call_expression``. Rust has no dedicated
    # async function node type — ``async fn`` is a ``function_item`` carrying a
    # ``function_modifiers`` child — so ``async_function_kinds`` stays empty and
    # ``RustPerfDialect.is_async_fn`` sniffs the modifier instead.
    call_kinds=frozenset({"call_expression"}),
    # ``x = ...`` is an ``assignment_expression``; ``x += ...`` a dedicated
    # ``compound_assignment_expr``. ``let`` (with any pattern) is the fresh-
    # binding form. ``if_let_expression`` / ``while_let_expression`` only exist
    # in older tree-sitter-rust grammars (current ones parse ``if let`` as an
    # ``if_expression`` with a ``let_condition``); listing them is harmless.
    assignment_kinds=frozenset({"assignment_expression"}),
    augmented_assign_kinds=frozenset({"compound_assignment_expr"}),
    local_decl_kinds=frozenset({"let_declaration"}),
    if_kinds=frozenset({"if_expression", "if_let_expression"}),
    block_kinds=frozenset({"block"}),
    return_kinds=frozenset({"return_expression"}),
    # ``?`` (``try_expression``) propagates an error out of the function -- an
    # early exit the CFG treats as a terminator and the Extract Method slicer
    # treats as a jump, so no span containing one is ever offered.
    raise_kinds=frozenset({"try_expression"}),
    exit_macro_kinds=frozenset({"macro_invocation"}),
    exit_macro_names=frozenset({"bail", "ensure", "try"}),
    break_kinds=frozenset({"break_expression"}),
    continue_kinds=frozenset({"continue_expression"}),
    await_kinds=frozenset({"await"}),
    await_scope_kinds=frozenset({"async_block"}),
    # Rust parses every statement-position control-flow expression inside an
    # ``expression_statement``; the CFG builder unwraps it to classify the real
    # node, and the slicer uses this as the expression-oriented marker for
    # tail-expression suppression.
    statement_wrapper_kinds=frozenset({"expression_statement"}),
    value_passthrough_kinds=frozenset(
        {
            "if_expression",
            "else_clause",
            "match_expression",
            "match_block",
            "match_arm",
            "unsafe_block",
        }
    ),
)


_KOTLIN = LanguageNodeMap(
    extends_class=_kotlin_extends_class,
    # ``abstract fun``, an interface ``fun`` and ``external fun`` have no ``function_body``.
    bodyless=lambda node: not any(c.type == "function_body" for c in node.children),
    ctor_kinds=frozenset({"secondary_constructor"}),
    # ``@Provides`` / ``@Bean``: the container fills the parameters.
    # ``@Composable``: Compose takes UI state as flat parameters by design.
    # ``@Test``: the runner calls it.
    fixed_signature_markers=frozenset({"override", "Provides", "Bean", "Composable", "Test"}),
    bound_param_markers=_JVM_BOUND_PARAM_MARKERS,
    scalar_type_names=frozenset(
        {"Int", "Long", "Short", "Byte", "Boolean", "Char", "Float", "Double", "String", "UInt", "ULong"}
    ),
    function_kinds=frozenset({"function_declaration"}),
    lambda_kinds=frozenset({"lambda_literal", "anonymous_function"}),
    branch_kinds=frozenset({"if_expression"}),
    loop_kinds=frozenset({"for_statement", "while_statement", "do_while_statement"}),
    foreach_kinds=frozenset({"for_statement"}),
    try_kinds=frozenset({"try_expression"}),
    catch_kinds=frozenset({"catch_block"}),
    switch_kinds=frozenset({"when_expression"}),
    case_kinds=frozenset({"when_entry"}),
    boolean_operator_kinds=frozenset(),
    boolean_operator_text_kinds=frozenset({"binary_expression"}),
    # Methods group under a ``class_body``; ``object_declaration`` (singletons
    # / companion objects) groups them the same way. Member access is
    # ``receiver.member`` via ``navigation_expression``; the instance receiver
    # is a ``this_expression`` whose text is ``this``. Idiomatic Kotlin omits
    # ``this.``; bare names resolve through the declared properties (a
    # primary-constructor ``val``/``var`` included) and sibling functions.
    class_kinds=frozenset({"class_declaration", "object_declaration"}),
    self_identifiers=frozenset({"this"}),
    member_access_kinds=frozenset({"navigation_expression"}),
    field_decl_kinds=frozenset({"property_declaration", "class_parameter"}),
    binding_kinds=frozenset({"variable_declaration", "parameter", "catch_block"}),
    identifier_kinds=frozenset({"identifier", "simple_identifier"}),
    nested_type_kinds=frozenset({"companion_object"}),
    # Kotlin has no bare ``assert`` keyword; ``assertEquals(...)`` /
    # ``assertTrue(...)`` are plain calls placed directly in the statement
    # list (no ``expression_statement`` wrapper).
    assert_call_kinds=frozenset({"call_expression"}),
    # The perf pass. Kotlin has no ``new``: a constructor (``OkHttpClient()``)
    # is an ordinary ``call_expression`` over a bare ``identifier``, so one kind
    # covers calls and construction alike. ``suspend`` is a modifier TOKEN, not
    # a node type, so ``async_function_kinds`` stays empty and
    # ``KotlinPerfDialect.is_async_fn`` sniffs the modifier instead (the same
    # posture Rust takes for ``async fn``).
    call_kinds=frozenset({"call_expression"}),
)

# tree-sitter-swift names a struct, an enum, an extension and an actor
# ``class_declaration`` like a class, so one class kind covers them all; a
# ``protocol_declaration`` holds requirements with no bodies and is left out.
#
# A computed property is a function unit: ``computed_property`` holds either
# the bare getter's statements or its ``get`` / ``set`` accessors, and is also
# the body of a ``subscript``, which is why ``subscript_declaration`` is not a
# kind itself (the walk would stop at the nested one and count nothing).
# ``willSet`` / ``didSet`` are one unit the same way.
_SWIFT = LanguageNodeMap(
    function_kinds=frozenset(
        {
            "function_declaration",
            "init_declaration",
            "deinit_declaration",
            "computed_property",
            "willset_didset_block",
        }
    ),
    lambda_kinds=frozenset({"lambda_literal"}),
    # ``guard`` is a decision like ``if``: it has a condition and a path that
    # leaves. ``if let`` / ``guard let`` are the same nodes with a binding.
    # ``for x in xs where c`` and ``catch E where c`` filter with a
    # ``where_clause``: one more decision, no deeper nesting (a generic
    # constraint is a ``type_constraints`` node and is not one). A ``case ...
    # where c`` guard has no node of its own in this grammar and is not counted.
    branch_kinds=frozenset(
        {"if_statement", "guard_statement", "ternary_expression", "where_clause"}
    ),
    loop_kinds=frozenset({"for_statement", "while_statement", "repeat_while_statement"}),
    foreach_kinds=frozenset({"for_statement"}),
    # ``do`` opens the guarded region and each ``catch`` is a path out of it.
    # ``try`` / ``try?`` / ``try!`` mark a call that can throw and ``defer``
    # schedules cleanup: neither is a decision.
    try_kinds=frozenset({"do_statement"}),
    catch_kinds=frozenset({"catch_block"}),
    switch_kinds=frozenset({"switch_statement"}),
    case_kinds=frozenset({"switch_entry"}),
    boolean_operator_kinds=frozenset({"conjunction_expression", "disjunction_expression"}),
    class_kinds=frozenset({"class_declaration"}),
    self_identifiers=frozenset({"self"}),
    member_access_kinds=frozenset({"navigation_expression"}),
    field_decl_kinds=frozenset({"property_declaration"}),
    identifier_kinds=frozenset({"simple_identifier"}),
    ctor_kinds=frozenset({"init_declaration"}),
    # ``@objc`` exposes the method to Objective-C selectors and protocols,
    # which own its parameter list.
    fixed_signature_markers=frozenset({"override", "objc"}),
    supertype_clause_kinds=frozenset({"inheritance_specifier"}),
    scalar_type_names=frozenset(
        {
            "Int", "Int8", "Int16", "Int32", "Int64", "UInt", "UInt8", "UInt16", "UInt32",
            "UInt64", "Float", "Double", "CGFloat", "Bool", "String", "Substring", "Character",
            # C types as Swift imports them.
            "CInt", "CUnsignedInt", "CLong", "CUnsignedLong", "CShort", "CChar", "CBool",
            "CFloat", "CDouble",
        }
    ),
    # No assertion kinds: XCTest has no vocabulary row, so the test-quality
    # markers do not read Swift.
    call_kinds=frozenset({"call_expression"}),
    plain_guard_kinds=frozenset({"if_statement", "guard_statement"}),
)

_DART = LanguageNodeMap(
    fixed_signature_markers=frozenset({"override"}),
    scalar_type_names=frozenset({"int", "double", "num", "bool", "String"}),
    # Dart splits a function into a ``function_signature`` node whose body is
    # a SIBLING ``function_body`` node (members wrap the signature in
    # ``method_signature``). Keying ``function_kinds`` on the body measures
    # complexity/NLOC exactly right with the shared walker; the entry name
    # and parameter count come from the preceding signature sibling (see the
    # ``function_body`` handling in ``ast_utils`` / ``perf_walk``).
    function_kinds=frozenset({"function_body"}),
    # Matched on the signature sibling, not the body (``signature.is_constructor``).
    ctor_kinds=frozenset({"constructor_signature", "factory_constructor_signature"}),
    lambda_kinds=frozenset({"function_expression"}),
    # ``if_element`` is the collection-literal ``if`` (``[if (x) y]``);
    # ``conditional_expression`` is the ternary.
    branch_kinds=frozenset({"if_statement", "conditional_expression", "if_element"}),
    flat_ternary_kinds=frozenset({"conditional_expression"}),
    loop_kinds=frozenset({"for_statement", "while_statement", "do_statement", "for_element"}),
    try_kinds=frozenset({"try_statement"}),
    # A bare ``on FormatException {}`` arm without ``catch`` has no
    # catch_clause node; the CCN walk counts it on its own
    # (``cyclomatic._bare_on_handlers``).
    catch_kinds=frozenset({"catch_clause"}),
    switch_kinds=frozenset({"switch_statement", "switch_expression"}),
    case_kinds=frozenset(
        {"switch_statement_case", "switch_statement_default", "switch_expression_case"}
    ),
    # The grammar exposes dedicated operator nodes inside
    # logical_and_expression / logical_or_expression — one node per operator
    # occurrence, so no binary-node text sniffing is needed.
    boolean_operator_kinds=frozenset({"logical_and_operator", "logical_or_operator"}),
    # Method/size/CCN class facts only. Dart has no wrapper node for
    # ``this.member`` (receiver and ``.member`` selector are flat siblings)
    # and idiomatic Dart omits ``this.`` anyway, so member access stays
    # unmapped and LCOM4 sits at its "no signal" safety valve rather than
    # mis-firing on every class.
    class_kinds=frozenset({"class_definition", "mixin_declaration"}),
    self_identifiers=frozenset({"this"}),
    # ``assert(...)`` is a real statement in Dart. package:test ``expect()``
    # calls have no call-expression node type to key on (calls are selector
    # chains), so assertion-call runs are not counted — under-signal, safe.
    assert_kinds=frozenset({"assert_statement"}),
    # Calls are ``selector`` nodes carrying an ``argument_part``; the Dart
    # perf dialect's callee extraction filters out the non-call selectors.
    call_kinds=frozenset({"selector"}),
)

_CPP = LanguageNodeMap(
    misread_scope=misread_scope_keyword,
    extends_class=_cpp_extends_class,
    fixed_signature_markers=frozenset({"override", "final"}),
    fixed_abi_kinds=frozenset({"linkage_specification"}),
    scalar_type_names=_C_SCALARS
    | frozenset({"string", "wstring", "string_view", "wstring_view"}),
    function_kinds=frozenset({"function_definition"}),
    lambda_kinds=frozenset({"lambda_expression"}),
    branch_kinds=frozenset({"if_statement", "conditional_expression"}),
    flat_ternary_kinds=frozenset({"conditional_expression"}),
    loop_kinds=frozenset({"for_statement", "while_statement", "do_statement", "for_range_loop"}),
    foreach_kinds=frozenset({"for_range_loop"}),
    try_kinds=frozenset({"try_statement"}),
    catch_kinds=frozenset({"catch_clause"}),
    switch_kinds=frozenset({"switch_statement"}),
    case_kinds=frozenset({"case_statement"}),
    boolean_operator_kinds=frozenset(),
    boolean_operator_text_kinds=frozenset({"binary_expression"}),
    # ``class_specifier`` / ``struct_specifier`` group methods in a
    # ``field_declaration_list``. ``field_expression`` covers both
    # ``this->member`` and ``obj.member``; the instance receiver is the
    # ``this`` node. Bare ``m_x`` resolves through the class body's
    # ``field_declaration``s; one whose declarator is a function is a method
    # declared here and defined out of line, never a field.
    class_kinds=frozenset({"class_specifier", "struct_specifier"}),
    self_identifiers=frozenset({"this"}),
    # ``qualified_identifier`` (``Other::a``) names another scope's member.
    member_access_kinds=frozenset({"field_expression", "qualified_identifier"}),
    field_decl_kinds=frozenset({"field_declaration"}),
    binding_kinds=frozenset(
        {
            "parameter_declaration",
            "optional_parameter_declaration",
            "init_declarator",
            "declaration",
            "for_range_loop",
            "structured_binding_declarator",
        }
    ),
    identifier_kinds=frozenset({"identifier", "field_identifier"}),
    # GoogleTest / Catch2 / Boost.Test macros: ``EXPECT_EQ`` / ``ASSERT_EQ`` /
    # ``ASSERT_TRUE`` are ordinary calls (``expect``/``assert`` prefix matched
    # case-insensitively).
    assert_call_kinds=frozenset({"call_expression"}),
    # The perf pass needs both forms: ``db.execute()`` / ``std::fs::read()``
    # (``call_expression``) and ``new Client()`` (``new_expression``, which the
    # grammar does NOT spell as a call). C++ has no ``async``/``await``, so
    # ``async_function_kinds`` stays empty and ``blocking_sync_in_async`` is
    # deliberately unimplemented rather than faked onto ``std::async``.
    call_kinds=frozenset({"call_expression", "new_expression"}),
    # ``x = …`` and ``x += …`` are both an ``assignment_expression`` (the
    # dialect tells them apart by the ``operator`` token, as in Java and Go), so
    # the augmented set stays empty. ``int x = 1, y = 2;`` is one
    # ``declaration`` nesting one ``init_declarator`` per bound name.
    # ``conditional_expression`` is in ``branch_kinds`` for CCN but NOT in
    # ``if_kinds``: a ternary is an expression, not a CFG statement.
    assignment_kinds=frozenset({"assignment_expression"}),
    local_decl_kinds=frozenset({"declaration"}),
    if_kinds=frozenset({"if_statement"}),
    plain_guard_kinds=frozenset({"if_statement"}),
    block_kinds=frozenset({"compound_statement"}),
    # ``co_return`` / ``co_yield`` leave a coroutine like ``return`` / ``yield``.
    return_kinds=frozenset({"return_statement", "co_return_statement"}),
    raise_kinds=frozenset({"throw_statement"}),
    break_kinds=frozenset({"break_statement"}),
    continue_kinds=frozenset({"continue_statement"}),
    label_kinds=_LABEL_KINDS,
    goto_kinds=_GOTO_KINDS,
    yield_kinds=frozenset({"co_yield_statement"}),
    # A coroutine carries no ``async`` token, so a span holding one is never
    # offered as a mechanical extraction.
    await_kinds=frozenset({"co_await"}),
)

_C = LanguageNodeMap(
    misread_scope=misread_scope_keyword,
    scalar_type_names=_C_SCALARS,
    function_kinds=frozenset({"function_definition"}),
    lambda_kinds=frozenset(),
    branch_kinds=frozenset({"if_statement", "conditional_expression"}),
    flat_ternary_kinds=frozenset({"conditional_expression"}),
    loop_kinds=frozenset({"for_statement", "while_statement", "do_statement"}),
    try_kinds=frozenset(),
    catch_kinds=frozenset(),
    switch_kinds=frozenset({"switch_statement"}),
    case_kinds=frozenset({"case_statement"}),
    boolean_operator_kinds=frozenset(),
    boolean_operator_text_kinds=frozenset({"binary_expression"}),
    class_kinds=frozenset(),
    self_identifiers=frozenset(),
    member_access_kinds=frozenset(),
    assert_call_kinds=frozenset({"call_expression"}),
    call_kinds=frozenset({"call_expression"}),
    assignment_kinds=frozenset({"assignment_expression"}),
    local_decl_kinds=frozenset({"declaration"}),
    if_kinds=frozenset({"if_statement"}),
    plain_guard_kinds=frozenset({"if_statement"}),
    block_kinds=frozenset({"compound_statement"}),
    return_kinds=frozenset({"return_statement"}),
    raise_kinds=frozenset(),
    break_kinds=frozenset({"break_statement"}),
    continue_kinds=frozenset({"continue_statement"}),
    label_kinds=_LABEL_KINDS,
    goto_kinds=_GOTO_KINDS,
)

_CSHARP = LanguageNodeMap(
    extends_class=_csharp_extends_class,
    bodyless=_no_body_field,
    ctor_kinds=frozenset({"constructor_declaration"}),
    # ``override`` modifier and data-driven tests, whose arguments the runner
    # supplies.
    fixed_signature_markers=frozenset(
        {
            "override",
            "Theory", "InlineData", "MemberData", "ClassData", "DataRow", "DataTestMethod",
            "DynamicData", "TestCase", "TestCaseSource",
        }
    ),
    explicit_impl_kinds=frozenset({"explicit_interface_specifier"}),
    public_api_modifiers=frozenset({"public", "protected"}),
    public_api_type_kinds=frozenset(
        {
            "class_declaration", "struct_declaration", "record_declaration",
            "record_struct_declaration", "interface_declaration",
        }
    ),
    scalar_type_names=frozenset(
        {
            "bool", "byte", "sbyte", "char", "short", "ushort", "int", "uint", "long", "ulong",
            "float", "double", "decimal", "string", "nint", "nuint", "String", "Boolean",
            "Int16", "Int32", "Int64", "UInt16", "UInt32", "UInt64", "Double", "Single",
        }
    ),
    function_kinds=frozenset(
        {"method_declaration", "constructor_declaration", "local_function_statement"}
    ),
    lambda_kinds=frozenset({"lambda_expression"}),
    branch_kinds=frozenset({"if_statement", "conditional_expression"}),
    flat_ternary_kinds=frozenset({"conditional_expression"}),
    loop_kinds=frozenset({"for_statement", "while_statement", "foreach_statement", "do_statement"}),
    foreach_kinds=frozenset({"foreach_statement"}),
    try_kinds=frozenset({"try_statement"}),
    catch_kinds=frozenset({"catch_clause"}),
    switch_kinds=frozenset({"switch_statement", "switch_expression"}),
    case_kinds=frozenset({"switch_section", "switch_expression_arm"}),
    boolean_operator_kinds=frozenset(),
    boolean_operator_text_kinds=frozenset({"binary_expression"}),
    # ``class``/``struct``/``record`` declarations group methods in a
    # ``declaration_list``. ``member_access_expression`` covers
    # ``this.member`` (and ``obj.member``); ``this`` is the receiver token.
    # Properties are state as much as fields are. A ``partial`` class is
    # never scored: its other parts live in files this pass does not see.
    class_kinds=frozenset({"class_declaration", "struct_declaration", "record_declaration"}),
    self_identifiers=frozenset({"this"}),
    member_access_kinds=frozenset({"member_access_expression"}),
    field_decl_kinds=frozenset(
        {"field_declaration", "property_declaration", "event_field_declaration"}
    ),
    binding_kinds=frozenset(
        {
            "variable_declarator",
            "parameter",
            "foreach_statement",
            "catch_declaration",
            "declaration_expression",
            "declaration_pattern",
            "tuple_pattern",
            "single_variable_designation",
            "implicit_parameter",
            "lambda_expression",
        }
    ),
    identifier_kinds=frozenset({"identifier"}),
    nested_type_kinds=frozenset({"interface_declaration", "enum_declaration"}),
    # xUnit / NUnit / MSTest: ``Assert.Equal(...)`` / ``Assert.True(...)`` are
    # invocations whose callee chain begins with ``Assert``.
    assert_call_kinds=frozenset({"invocation_expression"}),
    call_kinds=frozenset({"invocation_expression"}),
    # ``x = ...`` and ``x += ...`` are both an ``assignment_expression`` (the
    # dialect tells them apart by the ``operator`` token, as in Java and Go), so
    # the augmented set stays empty.
    assignment_kinds=frozenset({"assignment_expression"}),
    local_decl_kinds=frozenset(
        {"local_declaration_statement", "using_statement", "variable_declaration"}
    ),
    if_kinds=frozenset({"if_statement"}),
    plain_guard_kinds=frozenset({"if_statement"}),
    block_kinds=frozenset({"block"}),
    return_kinds=frozenset({"return_statement", "yield_statement"}),
    raise_kinds=frozenset({"throw_statement"}),
    break_kinds=frozenset({"break_statement"}),
    continue_kinds=frozenset({"continue_statement"}),
    label_kinds=_LABEL_KINDS,
    goto_kinds=_GOTO_KINDS,
    scoped_resource_decl_kinds=frozenset({"local_declaration_statement"}),
    scoped_resource_decl_tokens=frozenset({"using"}),
    # ``await x``, ``await foreach`` and ``await using`` all carry the token.
    # An ``async delegate { }`` owns its awaits as a lambda does.
    await_kinds=frozenset({"await"}),
    await_scope_kinds=frozenset({"anonymous_method_expression"}),
)


def _scala_symbolic_logic(node: Node) -> bool:
    """``a && b`` / ``a || b``, not a DSL's infix ``and`` / ``or``."""
    operator = node.child_by_field_name("operator")
    return operator is not None and operator.text in (b"&&", b"||")


_SCALA = LanguageNodeMap(
    fixed_signature_markers=frozenset({"override"}),
    scalar_type_names=frozenset(
        {"Int", "Long", "Short", "Byte", "Boolean", "Char", "Float", "Double", "String"}
    ),
    # ``function_definition`` is a ``def`` with a body (expression or block);
    # abstract ``def``s parse as ``function_declaration`` (no body, nothing to
    # measure). ``given_definition`` is deliberately NOT a function kind: a
    # ``given ... with {}`` instance nests real ``function_definition`` members,
    # and function collection stops descending at a function boundary, so
    # mapping ``given`` would swallow its methods; leaving it unmapped lets the
    # traversal find them individually (alias givens are values, not bodies).
    function_kinds=frozenset({"function_definition"}),
    # A partial-function literal (``{ case n => ... }``) is a ``case_block``,
    # shared with ``match`` / ``catch``, so it cannot be a lambda kind without
    # every match arm block becoming a module-level entry; its cases still
    # count via ``case_kinds`` and its body rolls up into the enclosing def.
    lambda_kinds=frozenset({"lambda_expression"}),
    # Scala ``if`` is an expression; ``guard`` covers both for-comprehension
    # filters (``for (i <- xs if i > 0)``) and match-case guards
    # (``case n if n > 0``), each an inline decision point (flat, see
    # ``_FLAT_BRANCH_KINDS``).
    branch_kinds=frozenset({"if_expression", "guard"}),
    # A for-comprehension is a loop for nesting/CCN purposes even though it
    # desugars to flatMap: this matches developer intuition.
    loop_kinds=frozenset({"for_expression", "while_expression", "do_while_expression"}),
    foreach_kinds=frozenset({"for_expression"}),
    try_kinds=frozenset({"try_expression"}),
    # ``catch`` takes a ``case_block``; each handler is a ``case_clause`` that
    # already counts via ``case_kinds`` (per-handler parity with Python's
    # per-``except`` counting). Mapping ``catch_clause`` too would double-count
    # every single-case catch.
    catch_kinds=frozenset(),
    switch_kinds=frozenset({"match_expression"}),
    case_kinds=frozenset({"case_clause"}),
    boolean_operator_kinds=frozenset(),
    # ``&&`` / ``||`` are ``operator_identifier`` tokens inside a generic
    # ``infix_expression``, the text sniff. Infix ``and`` / ``or`` is never
    # one: ``Boolean`` has no such methods, so they are a DSL's (ScalaTest
    # ``be > 1 and be < 5``, Spark ``col("a") > 1 and col("b") < 2``).
    boolean_operator_text_kinds=frozenset({"infix_expression"}),
    logical_operator=_scala_symbolic_logic,
    # ``object`` (singletons / companions), ``trait``, and Scala 3 ``enum``
    # bodies all group methods the same way a class body does; case classes
    # are plain ``class_definition``s.
    class_kinds=frozenset(
        {"class_definition", "object_definition", "trait_definition", "enum_definition"}
    ),
    supertype_clause_kinds=frozenset({"extends_clause"}),
    # Self-type aliases (``self =>``) are skipped: bare and aliased implicit
    # receivers degrade to the LCOM4 "no signal" valve, same documented limit
    # as Kotlin.
    self_identifiers=frozenset({"this"}),
    # ``field_expression`` (fields ``value`` / ``field``) covers both
    # ``this.field`` and ``this.method()`` (the latter nests one inside a
    # ``call_expression``).
    member_access_kinds=frozenset({"field_expression"}),
    # Plain ``assert(...)`` and munit/JUnit-style ``assertEquals(...)`` are
    # calls; ScalaTest's infix DSL (``x shouldBe y``) has no assert-prefixed
    # callee and is a documented gap (under-signal, safe).
    assert_call_kinds=frozenset({"call_expression"}),
    # ``instance_expression`` is ``new Foo(...)``, needed so a constructor at
    # an I/O boundary inside a loop is caught (JVM interop, as in Java).
    call_kinds=frozenset({"call_expression", "instance_expression"}),
    # Scala has no async syntax; the perf dialect's ``is_async_fn`` sniffs a
    # declared ``Future[...]`` return type instead.
    #
    # Dataflow (Extract Method). ``x = e`` is an ``assignment_expression``;
    # ``val`` / ``var`` (``lazy val`` too) are the declarations. Compound
    # assignment (``x += 1``) is NOT an assignment node: it is an
    # ``infix_expression`` whose operator text ends in ``=``, the same node as
    # ``a + b``, so it cannot be an ``augmented_assign_kinds`` member (the
    # slicer would read every infix as a write) and that set stays empty; the
    # dialect finds the write by the operator text instead. ``if`` / ``match`` /
    # ``try`` / ``return`` / ``throw`` are expressions, mapped to their
    # statement-level kinds. ``break_kinds`` / ``continue_kinds`` stay empty:
    # Scala has no such keywords (``break()`` is a library call).
    assignment_kinds=frozenset({"assignment_expression"}),
    local_decl_kinds=frozenset({"val_definition", "var_definition"}),
    if_kinds=frozenset({"if_expression"}),
    # ``indented_block`` is the Scala 3 brace-less ``block``.
    block_kinds=frozenset({"block", "indented_block"}),
    return_kinds=frozenset({"return_expression"}),
    raise_kinds=frozenset({"throw_expression"}),
    # Scala is expression-oriented: a block's last expression is its value, so
    # a span ending on it would drop that value when lifted. A non-empty
    # ``statement_wrapper_kinds`` is the slicer's marker for such a grammar and
    # makes it refuse those spans. tree-sitter-scala wraps no statement, so the
    # kind named here is one it never emits, which keeps the CFG builder's
    # unwrapping inert. Ceiling: any block whose last statement is not a
    # ``val`` / ``var`` is taken to carry a value (a ``Unit`` loop included).
    statement_wrapper_kinds=frozenset({"expression_statement"}),
    # A ``return`` inside a lambda is a non-local return: it exits the
    # enclosing ``def``, so it keeps the span from being lifted.
    lambda_exit_kinds=frozenset({"return_expression"}),
)


def _ruby_static_method_name(arg: Node) -> str | None:
    """Extract a static symbol or string name from a ``define_method`` argument."""
    if arg.type == "simple_symbol":
        text = (arg.text or b"").decode("utf-8", errors="replace")
        return text[1:] if text.startswith(":") and len(text) > 1 else None
    if arg.type not in ("string", "delimited_symbol"):
        return None
    if any(child.type != "string_content" for child in arg.named_children):
        return None
    name = "".join(
        (child.text or b"").decode("utf-8", errors="replace") for child in arg.named_children
    )
    return name or None


def _ruby_define_method_name(node: Node) -> str | None:
    """Method name for a Ruby ``define_method(:name) do ... end`` block, or ``None``."""
    call = node.parent
    if call is None or call.type != "call":
        return None
    block = call.child_by_field_name("block")
    method = call.child_by_field_name("method")
    receiver = call.child_by_field_name("receiver")
    if (
        block is None
        or block.id != node.id
        or method is None
        or method.text != b"define_method"
        or (receiver is not None and receiver.type != "self")
    ):
        return None
    args = call.child_by_field_name("arguments")
    if args is None or not args.named_children:
        return None
    return _ruby_static_method_name(args.named_children[0])


_RUBY = LanguageNodeMap(
    ctor_names=frozenset({"initialize"}),
    # NB (grammar-wide): tree-sitter-ruby names keyword tokens after their
    # parent node (an ``if`` node contains an unnamed ``if`` token of type
    # ``"if"``); the walkers' ``is_named`` guards keep those tokens from
    # double-counting.
    function_kinds=frozenset({"method", "singleton_method"}),
    extra_unit_kinds=frozenset({"do_block", "block"}),
    extra_unit_name=_ruby_define_method_name,
    # Only the ``->`` literal is a closure-shaped entry. ``block`` /
    # ``do_block`` are deliberately NOT lambda kinds: Ruby code is block-heavy
    # and every ``items.each do … end`` would otherwise read as a nested
    # closure; block bodies roll up into the enclosing method instead.
    # (``lambda { }`` / ``proc { }`` parse as plain calls with a block and
    # likewise roll up.)
    lambda_kinds=frozenset({"lambda"}),
    # ``conditional`` is the ternary; the one-line modifier forms (``return x
    # if cond``) are flat decision points (see ``_FLAT_BRANCH_KINDS``), as is
    # the inline ``x rescue nil`` (``rescue_modifier`` — a catch shape, but an
    # inline one, so it lives here with the other flat branches).
    branch_kinds=frozenset(
        {
            "if",
            "unless",
            "elsif",
            "if_modifier",
            "unless_modifier",
            "conditional",
            "rescue_modifier",
        }
    ),
    # ``loop do … end`` and ``.each``/``.map`` blocks are method calls, not
    # loop nodes — the perf dialect recognises them via ``block_loop_body``;
    # for CCN/nesting they roll up like any other block (documented choice:
    # block-heavy Ruby would otherwise nest everything).
    loop_kinds=frozenset({"while", "until", "for", "while_modifier", "until_modifier"}),
    foreach_kinds=frozenset({"for"}),
    try_kinds=frozenset({"begin"}),
    # A method-level ``rescue`` (no ``begin``) is the same ``rescue`` node
    # nested directly in the method body — counted identically.
    catch_kinds=frozenset({"rescue"}),
    switch_kinds=frozenset({"case", "case_match"}),
    case_kinds=frozenset({"when", "in_clause"}),
    boolean_operator_kinds=frozenset(),
    # ``&&`` / ``||`` / ``and`` / ``or`` are operator tokens inside a generic
    # ``binary`` node — the text sniff.
    boolean_operator_text_kinds=frozenset({"binary"}),
    class_kinds=frozenset({"class", "module", "singleton_class"}),
    self_identifiers=frozenset({"self"}),
    # LCOM4 stays at its "no signal" valve: idiomatic Ruby reaches state via
    # receiver-less ``@ivar`` reads and bare sibling-method calls, so the only
    # mappable shape (an explicit ``self.member`` call) is too sparse to build
    # an honest cohesion graph on — partial evidence would inflate LCOM4 into
    # false ``low_cohesion`` hits. ``@ivar`` text grouping is the follow-up.
    # Class size / method-count / max-CCN facts still work off ``class_kinds``.
    member_access_kinds=frozenset(),
    # minitest ``assert_equal`` / bare ``assert`` and RSpec ``expect(...)``
    # are all ``call`` nodes and match the shared assert/expect prefix rule;
    # minitest's ``refute_*`` family does not (under-signal, safe).
    assert_call_kinds=frozenset({"call"}),
    # ``subshell`` is a backtick command — its own node type, mapped so the
    # perf dialect can classify it as a subprocess sink.
    call_kinds=frozenset({"call", "subshell"}),
    plain_guard_kinds=frozenset({"if", "unless", "if_modifier", "unless_modifier"}),
    # Ruby has no async syntax; ``blocking_sync_in_async`` is n/a.
)


_SHELL = LanguageNodeMap(
    # Both `foo() {}` and `function foo {}` parse as function_definition; its
    # body is a sibling `compound_statement` the shared walker measures.
    function_kinds=frozenset({"function_definition"}),
    # Shell has no anonymous-function literal.
    lambda_kinds=frozenset(),
    # `elif` is its own clause (a branch); `else_clause` is not a decision.
    branch_kinds=frozenset({"if_statement", "elif_clause"}),
    # `until ...` parses as `while_statement` in tree-sitter-bash, so it is
    # covered here; `for ((;;))` is `c_style_for_statement`.
    loop_kinds=frozenset({"for_statement", "c_style_for_statement", "while_statement"}),
    foreach_kinds=frozenset({"for_statement"}),
    # No exceptions in shell (`trap` is not `try`).
    try_kinds=frozenset(),
    catch_kinds=frozenset(),
    switch_kinds=frozenset({"case_statement"}),
    case_kinds=frozenset({"case_item"}),
    boolean_operator_kinds=frozenset(),
    # `cmd && other` / `cmd || exit 1` parse as a `list` node carrying the
    # operator as a direct `&&` / `||` token — the walker sniffs that token.
    # This counts the guard idiom (`cmd || exit 1`) as +1 CCN, which is honest:
    # shell branching IS chained command lists.
    boolean_operator_text_kinds=frozenset({"list"}),
    # No classes, no assertions, no perf/dataflow dialect for shell.
)


# Pascal operators that only take numbers; a comparison is integer-typed
# when its other side is one.
_PASCAL_ARITHMETIC = frozenset({"kAdd", "kSub", "kMul", "kDiv", "kFdiv", "kMod", "kShl", "kShr"})
_PASCAL_BITWISE = frozenset({"kAnd", "kOr", "kXor"})
_PASCAL_COMPARISON = frozenset({"kEq", "kNeq", "kLt", "kLte", "kGt", "kGte"})


def _pascal_unparen(node: Node | None) -> Node | None:
    while node is not None and node.type == "exprParens" and node.named_children:
        node = node.named_children[0]
    return node


def _pascal_operator(node: Node) -> str:
    operator = node.child_by_field_name("operator")
    return operator.type if operator is not None else ""


def _pascal_integer(node: Node | None) -> bool:
    """A number, arithmetic, or a bitwise ``and`` / ``or`` / ``xor`` over one."""
    node = _pascal_unparen(node)
    if node is None:
        return False
    if node.type == "literalNumber":
        return True
    if node.type != "exprBinary":
        return False
    operator = _pascal_operator(node)
    if operator in _PASCAL_ARITHMETIC:
        return True
    return operator in _PASCAL_BITWISE and any(
        _pascal_integer(node.child_by_field_name(side)) for side in ("lhs", "rhs")
    )


def _pascal_not_bitwise(node: Node) -> bool:
    """``A and B`` on conditions, not ``Flags and $FF`` or ``(F and M) <> 0``."""
    expr = node.parent
    if expr is None or _pascal_integer(expr):
        return False
    outer = expr.parent
    while outer is not None and outer.type == "exprParens":
        outer = outer.parent
    if outer is None or outer.type != "exprBinary":
        return True
    if _pascal_operator(outer) not in _PASCAL_COMPARISON:
        return True
    return not any(_pascal_integer(outer.child_by_field_name(side)) for side in ("lhs", "rhs"))


_PERL = LanguageNodeMap(
    function_kinds=frozenset({"subroutine_declaration_statement", "method_declaration_statement"}),
    lambda_kinds=frozenset({"anonymous_subroutine_expression", "anonymous_method_expression"}),
    # ``conditional_statement`` is ``if`` and ``unless``; ``elsif`` is its own
    # node (a chain continuation); ``conditional_expression`` is the ternary.
    # The statement modifiers (``return if $x``) are flat decision points.
    branch_kinds=frozenset(
        {
            "conditional_statement",
            "elsif",
            "conditional_expression",
            "postfix_conditional_expression",
        }
    ),
    flat_ternary_kinds=frozenset({"conditional_expression"}),
    # ``loop_statement`` is ``while`` and ``until``; ``for_statement`` is the
    # list form of ``for`` / ``foreach``.
    loop_kinds=frozenset(
        {
            "for_statement",
            "cstyle_for_statement",
            "loop_statement",
            "postfix_for_expression",
            "postfix_loop_expression",
        }
    ),
    foreach_kinds=frozenset({"for_statement", "postfix_for_expression"}),
    # The grammar has no catch node (the catch block sits inline in
    # ``try_statement``), so no catch is counted rather than one guessed.
    # ``eval { } or do { }`` is counted through its ``or``.
    try_kinds=frozenset({"try_statement"}),
    catch_kinds=frozenset(),
    switch_kinds=frozenset(),
    case_kinds=frozenset(),
    boolean_operator_kinds=frozenset(),
    # ``&&`` / ``||`` sit in ``binary_expression``; ``and`` / ``or`` in
    # ``lowprec_logical_expression``. Both carry the operator as a token.
    boolean_operator_text_kinds=frozenset({"binary_expression", "lowprec_logical_expression"}),
    block_kinds=frozenset({"block"}),
)


# Commands the Tcl grammar leaves generic that iterate (EDA shells add
# ``foreach_in_collection``); ``dict for`` / ``dict map`` are matched below.
_TCL_LOOP_COMMANDS = frozenset({b"for", b"foreach_in_collection", b"lmap"})
_TCL_DICT_LOOPS = frozenset({b"for", b"map"})


def _tcl_command_name(node: Node) -> bytes | None:
    if node.type != "command":
        return None
    name = node.child_by_field_name("name")
    return name.text if name is not None and name.type == "simple_word" else None


def _tcl_command_kind(node: Node) -> str | None:
    """The loop / switch / arm a generic Tcl node stands for."""
    if is_tcl_switch_arm_body(node):
        return "tcl_switch_arm"
    name = _tcl_command_name(node)
    # A switch arm's pattern parses as a command named by the pattern.
    if name is None or is_tcl_switch_arm(node):
        return None
    if name in _TCL_LOOP_COMMANDS:
        return "tcl_loop"
    if name == b"switch":
        return "tcl_switch"
    if name == b"dict":
        words = node.child_by_field_name("arguments")
        first = words.named_children[0] if words is not None and words.named_children else None
        if first is not None and first.text in _TCL_DICT_LOOPS:
            return "tcl_loop"
    return None


_TCL = LanguageNodeMap(
    function_kinds=frozenset({"procedure"}),
    lambda_kinds=frozenset(),
    # ``elseif`` is its own node (a chain continuation); ``else`` is not a
    # decision. ``ternary_expr`` sits inside ``expr``.
    branch_kinds=frozenset({"if", "elseif", "ternary_expr"}),
    # ``for`` / ``foreach_in_collection`` / ``lmap`` / ``dict for`` are
    # generic commands, mapped to ``tcl_loop`` by ``command_kind``.
    loop_kinds=frozenset({"foreach", "while", "tcl_loop"}),
    foreach_kinds=frozenset({"foreach"}),
    # ``catch {script}`` mostly swallows an error; the ``if`` testing its
    # result is the branch. ``try``'s ``on`` / ``trap`` handlers have no node
    # of their own, so no catch is counted rather than one guessed.
    try_kinds=frozenset({"try", "catch"}),
    catch_kinds=frozenset(),
    switch_kinds=frozenset({"tcl_switch"}),
    case_kinds=frozenset({"tcl_switch_arm"}),
    boolean_operator_kinds=frozenset(),
    # ``&&`` / ``||`` sit in ``binop_expr`` as operator tokens.
    boolean_operator_text_kinds=frozenset({"binop_expr"}),
    command_kind=_tcl_command_kind,
    case_children=tcl_switch_arm_bodies,
    # A switch arm whose pattern is ``proc`` parses as a ``procedure``.
    local_value=is_tcl_switch_arm,
)


_PASCAL = LanguageNodeMap(
    # ``defProc`` pairs a signature (``header: declProc``) with a ``body``
    # block field -- the interface-only ``declProc`` forward/interface
    # declaration carries no body and is deliberately NOT a function kind
    # (nothing to walk; the implementation-section ``defProc`` is the one
    # physical node with a measurable body). Anonymous procedure/function
    # literals (``Proc := procedure begin ... end``) are a distinct
    # ``lambda`` node type that also carries its own ``body`` field.
    function_kinds=frozenset({"defProc"}),
    lambda_kinds=frozenset({"lambda"}),
    # ``if`` / ``ifElse`` are two distinct node types for bare-then vs.
    # then/else. An ``else if`` chain nests a fresh ``if``/``ifElse`` one
    # level inside the ``else`` field rather than a flat elif-clause, so the
    # recursive walker already counts one branch per level without special
    # casing.
    branch_kinds=frozenset({"if", "ifElse"}),
    # ``for`` is the counted ``for i := a to b do`` loop; ``foreach`` is the
    # distinct ``for x in collection do`` grammar node (its own node type,
    # not a variant of ``for``) -- both are loops and must both count.
    loop_kinds=frozenset({"for", "foreach", "while", "repeat"}),
    foreach_kinds=frozenset({"foreach"}),
    try_kinds=frozenset({"try"}),
    # A bound handler (``on E: Exception do``) is an ``exceptionHandler``
    # node; a bare ``except ... end`` with no ``on`` clauses has no such
    # node at all (the statements sit directly under ``except``), so a
    # parameterless catch-all is undercounted -- the safe direction.
    catch_kinds=frozenset({"exceptionHandler"}),
    switch_kinds=frozenset({"case"}),
    # The ``else`` branch of a ``case`` has no dedicated node (its
    # statements sit directly under ``case``, same shape as the bare
    # ``except``), so it doesn't add a caseCase count -- undercounted, safe.
    case_kinds=frozenset({"caseCase"}),
    # ``and`` / ``or`` are named keyword-TOKEN node types in this grammar
    # (``kAnd`` / ``kOr``, siblings of the operands inside ``exprBinary``),
    # not generic operator text inside a binary node, so no text-sniffing
    # set is needed here (unlike the C-family languages above).
    boolean_operator_kinds=frozenset({"kAnd", "kOr"}),
    # ... unless the operands are integers: ``Flags and $FF`` masks bits.
    logical_operator=_pascal_not_bitwise,
    # DUnit's ``Check`` / ``CheckEquals`` / ``Fail`` family are ordinary calls
    # named in ``asserts/lexicon.py``'s Pascal row (broad tier); DUnitX's
    # ``Assert.AreEqual`` / ``Assert.IsTrue`` / ... need no row at all -- the
    # narrow tier already matches any callee chain with an ``assert``-prefixed
    # identifier, and ``Assert`` (the receiver) is one. Same for the RTL's own
    # ``Assert(cond, msg)`` runtime-assertion call.
    assert_call_kinds=frozenset({"exprCall"}),
    # A call in flat statement position -- ``CheckEquals(5, X);`` as much as a
    # structural statement -- sits directly under a ``statement`` wrapper, not
    # a node literally named ``expression_statement`` the way most grammars
    # this pass serves spell it.
    expr_stmt_kinds=frozenset({"statement"}),
    # Pascal declares a class's members (``declField``, ``declProc`` without
    # a body) in ``declClass`` and implements each method as a separate
    # top-level ``defProc TFoo.Bar``; ``class_analysis`` pairs the two by
    # the qualified name. Members are reached bare or through ``Self``.
    # ``declProp`` is not a field: it only forwards to one.
    class_kinds=frozenset({"declClass"}),
    self_identifiers=frozenset({"Self", "self", "SELF"}),
    member_access_kinds=frozenset({"exprDot"}),
    field_decl_kinds=frozenset({"declField"}),
    binding_kinds=frozenset({"declArg", "declVar"}),
    identifier_kinds=frozenset({"identifier"}),
    case_insensitive_names=True,
    property_kinds=frozenset({"declProp"}),
    if_kinds=frozenset({"if", "ifElse"}),
    # ``block`` is the ``begin ... end`` container; ``statements`` is the
    # grammar's OTHER flat statement-list node, used for a ``try``'s guarded
    # body and each ``except``/``finally`` clause's body (``try`` has no
    # ``begin``/``end`` of its own). Both are true statement-list containers,
    # so both belong here -- without ``statements``, every assertion inside a
    # ``try ... finally Free; end`` (a near-universal Delphi test idiom) was
    # invisible to the assertion pass and to mock-setup counting.
    block_kinds=frozenset({"block", "statements"}),
    # No dedicated ``return`` node -- ``Result := ...`` is an ordinary
    # assignment and a bare ``Exit`` / ``Exit(...)`` is an ordinary
    # identifier/call statement, so neither edges to the CFG exit specially
    # (safe under-signal, not a crash).
    return_kinds=frozenset(),
    raise_kinds=frozenset({"raise"}),
    # ``Break`` / ``Continue`` are ordinary identifiers (a bare
    # ``statement`` wrapping an ``identifier``), not dedicated node types --
    # same under-signal posture as ``return_kinds``.
    break_kinds=frozenset(),
    continue_kinds=frozenset(),
    with_kinds=frozenset({"with"}),
    # ``exprCall`` is the one call-expression node, covering both a bare
    # ``Foo(x)`` (``entity`` is an ``identifier``) and a method call
    # ``Obj.Foo(x)`` (``entity`` is an ``exprDot``). Feeds the perf pass
    # (``perf/dialects/pascal.py``).
    call_kinds=frozenset({"exprCall"}),
    # ``X := ...`` and FPC's ``X += ...`` are both ``assignment`` (the dialect
    # tells them apart by the operator node). Locals live in the routine's
    # ``var`` section, outside the body, and an inline ``var X := 1`` is an
    # assignment, so no statement is a local declaration.
    assignment_kinds=frozenset({"assignment"}),
    local_decl_kinds=frozenset(),
    # ``Exit`` / ``Exit(X)``, ``Halt``, ``Abort``, ``Break`` and ``Continue``
    # are ordinary identifiers and calls, so they are named here: a span
    # holding one is never lifted out, whose helper would jump from itself.
    exit_macro_kinds=frozenset({"statement", "exprCall"}),
    exit_macro_names=frozenset({"exit", "halt", "abort", "break", "continue"}),
    single_statement_bodies=True,
    structure_token_kinds=frozenset(
        {"kBegin", "kEnd", "kTry", "kExcept", "kFinally", "kRepeat", "kUntil", "kDo", "kThen", "kElse"}
    ),
    # A parenless call to a zero-argument procedure (``Q.Open;`` / ``Close;``)
    # has no ``exprCall`` node at all -- it is a bare ``identifier`` or
    # ``exprDot`` sitting directly under a ``statement`` wrapper (the same
    # wrapper ``Break``/``Continue``/``Exit`` use, per the comment above).
    # ``PascalPerfDialect.bare_statement_call`` tells the two apart.
    bare_call_wrapper_kinds=frozenset({"statement"}),
)


# Elixir definitions and directives all parse as ``call`` nodes (see the spec
# note in ingestion/languages/specs/elixir.py), so every role here is gated by
# target text rather than node type (``elixir.py`` reads what is inside one):
#
#   * function -- ``def``/``defp``/``defmacro``/``defmacrop`` and the ExUnit
#     ``test "..."`` macro (a case the runner collects), when they carry a
#     body: a protocol's ``def encode(value)`` or a defaults-only clause head
#     is a signature, not a unit. ``defdelegate`` and ``defguard`` declare
#     without a body and are left out.
#   * class -- ``defmodule``/``defprotocol``/``defimpl``: the module row.
#   * branch -- ``if``/``unless``/``with``. Each refutable ``<-`` step of a
#     ``with`` can fall through to its ``else``, so every step after the first
#     adds a flat point (``inline_decisions``); a bare-variable step always
#     matches and adds none. Its ``else`` arms are ``stab_clause``s.
#   * loop -- ``for``, plus a flat point per filter (Python's comprehension
#     ``if_clause``); a further generator is not a decision, as in Python.
#   * switch -- ``case``/``cond``/``receive``.
#
# The arm node types are real: a ``stab_clause`` is an arm of a ``case``, a
# ``cond``, a ``receive``, a ``fn`` and a ``rescue``/``else``/``catch``/``after``
# block alike, and counts through ``case_kinds`` in all of them, so no ``try``
# or ``catch`` mapping is needed (the same posture Scala takes). Every arm is a
# path, as every ``def`` clause is, so none is read as a lookup table
# (``arms_are_decisions``); only an ``fn``'s first clause is the base path
# (``clause_group_kinds``). Pipelines are ``binary_operator``s over ``|>`` and
# never match the operator text sniff; ``do:``-style keyword bodies sit under
# the def call and are walked with it.
_ELIXIR = LanguageNodeMap(
    function_kinds=frozenset({"call"}),
    function_target_texts=frozenset({"def", "defp", "defmacro", "defmacrop", "test"}),
    bodyless=lambda node: not has_body(node),
    group_clauses_by_name=True,
    lambda_kinds=frozenset({"anonymous_function"}),
    case_kinds=frozenset({"stab_clause"}),
    arms_are_decisions=True,
    clause_group_kinds=frozenset({"anonymous_function"}),
    inline_decisions=inline_decisions,
    # A do-block is the statement container of every construct (the def's own
    # body included, since the call carries no ``body`` field).
    block_kinds=frozenset({"do_block"}),
    # boolean operator tokens: and/or/&&/|| (the generic text sniff); guards
    # (``when``) are their operands' own operators, not extra branches.
    boolean_operator_kinds=frozenset(),
    boolean_operator_text_kinds=frozenset({"binary_operator"}),
    branch_kinds=frozenset(),
    branch_target_texts=frozenset({"if", "unless", "with"}),
    loop_kinds=frozenset(),
    loop_target_texts=frozenset({"for"}),
    try_kinds=frozenset(),
    catch_kinds=frozenset(),
    switch_kinds=frozenset(),
    switch_target_texts=frozenset({"case", "cond", "receive"}),
    class_kinds=frozenset({"call"}),
    class_target_texts=frozenset({"defmodule", "defprotocol", "defimpl"}),
    # Modules call their siblings bare (``helper(x)``), like Ruby; LCOM4
    # stays at its "no signal" valve rather than guessing.
    self_identifiers=frozenset(),
    member_access_kinds=frozenset(),
    # ExUnit's ``assert ...`` / ``refute ...`` are calls: the narrow prefix rule
    # takes the ``assert`` family and ``asserts/lexicon.py`` the rest.
    assert_call_kinds=frozenset({"call"}),
    call_kinds=frozenset(),
    doc_attributes=True,
)


def _fsharp_binds_a_value(node: Node) -> bool:
    """``let v = ...`` as opposed to ``let f x = ...``: no parameter list."""
    return node.type == "function_or_value_defn" and not any(
        child.type == "function_declaration_left" for child in node.children
    )


# Known undercount, in the walker rather than this map: ``walk_file`` walks the
# body node's children, so a body that IS one expression loses it and
# ``let f x = if x > 0 then 1 else 2`` scores 1.
#
# A second one: a value bound inside a function (``let v = if a then 1 else
# 2``) is a ``function_or_value_defn`` like a function, so the enclosing
# function's walk stops at it, and ``local_value`` keeps it from getting an
# entry of its own. Its branches are counted nowhere.
_FSHARP = LanguageNodeMap(
    function_kinds=frozenset({"function_or_value_defn", "member_defn"}),
    lambda_kinds=frozenset(),
    local_value=_fsharp_binds_a_value,
    branch_kinds=frozenset({"if_expression", "elif_expression"}),
    loop_kinds=frozenset({"for_expression", "while_expression"}),
    foreach_kinds=frozenset({"for_expression"}),
    try_kinds=frozenset({"try_expression"}),
    # A ``with`` handler and a ``match`` arm are the same node types here, so
    # one field has to serve both. ``case_kinds`` names ``rules``, the wrapper,
    # which counts the dispatch once; naming ``rule``, the arm, would score a
    # flat three-arm match 4 against Rust's 2. So a multi-handler ``with``
    # counts 1 rather than one per clause.
    catch_kinds=frozenset(),
    switch_kinds=frozenset({"match_expression"}),
    case_kinds=frozenset({"rules"}),
    boolean_operator_kinds=frozenset(),
    # ``a && b`` is an ``infix_expression`` whose ``infix_op`` child carries the
    # operator text, the same sniff as Scala.
    boolean_operator_text_kinds=frozenset({"infix_expression"}),
    class_kinds=frozenset({"anon_type_defn", "record_type_defn", "union_type_defn", "enum_type_defn"}),
    self_identifiers=frozenset(),
    member_access_kinds=frozenset(),
    assert_call_kinds=frozenset({"application_expression"}),
    call_kinds=frozenset({"application_expression"}),
    if_kinds=frozenset({"if_expression", "elif_expression"}),
)


_OBJC = LanguageNodeMap(
    # ``declaration`` covers every file-scope global and prototype here, so it
    # is a local decl rather than a function kind, as in ``_C``. It is also a
    # recursion boundary: as a function kind it stopped the walker descending
    # into a declaration, so a ternary in an initialiser counted nothing.
    function_kinds=frozenset({"function_definition", "method_definition"}),
    # A file-scope block is a ``declaration``, so name the block itself to keep
    # its complexity now that ``declaration`` is not a function kind.
    lambda_kinds=frozenset({"block_literal"}),
    branch_kinds=frozenset({"if_statement", "conditional_expression"}),
    flat_ternary_kinds=frozenset({"conditional_expression"}),
    # Fast enumeration parses as ``for_statement``; there is no
    # ``for_in_statement`` node in this grammar.
    loop_kinds=frozenset({"for_statement", "while_statement", "do_statement"}),
    try_kinds=frozenset({"try_statement"}),
    # CATCH, not TRY, adds to CCN and nesting.
    catch_kinds=frozenset({"catch_clause"}),
    switch_kinds=frozenset({"switch_statement"}),
    case_kinds=frozenset({"case_statement"}),
    boolean_operator_kinds=frozenset(),
    boolean_operator_text_kinds=frozenset({"binary_expression"}),
    class_kinds=frozenset({"class_interface", "class_implementation", "protocol_declaration"}),
    self_identifiers=frozenset({"self"}),
    member_access_kinds=frozenset(),
    assert_call_kinds=frozenset({"message_expression", "call_expression"}),
    call_kinds=frozenset({"message_expression", "call_expression"}),
    assignment_kinds=frozenset({"assignment_expression"}),
    local_decl_kinds=frozenset({"declaration"}),
    if_kinds=frozenset({"if_statement"}),
    block_kinds=frozenset({"compound_statement"}),
    return_kinds=frozenset({"return_statement"}),
    raise_kinds=frozenset(),
    break_kinds=frozenset({"break_statement"}),
    continue_kinds=frozenset({"continue_statement"}),
)


_PHP = LanguageNodeMap(
    ctor_names=frozenset({"__construct"}),
    # ``?string`` and ``int|string`` read as their members. PHP type names
    # are case-insensitive; ``String`` and ``INT`` are the spellings seen.
    scalar_type_names=frozenset(
        spelling
        for name in ("int", "float", "string", "bool", "true", "false")
        for spelling in (name, name.capitalize(), name.upper())
    ),
    bodyless=_no_body_field,
    function_kinds=frozenset({"function_definition", "method_declaration"}),
    lambda_kinds=frozenset({"anonymous_function", "arrow_function"}),
    branch_kinds=frozenset({"if_statement", "else_if_clause", "conditional_expression"}),
    flat_ternary_kinds=frozenset({"conditional_expression"}),
    loop_kinds=frozenset({"for_statement", "foreach_statement", "while_statement", "do_statement"}),
    foreach_kinds=frozenset({"foreach_statement"}),
    try_kinds=frozenset({"try_statement"}),
    catch_kinds=frozenset({"catch_clause"}),
    switch_kinds=frozenset({"switch_statement", "match_expression"}),
    case_kinds=frozenset({"case_statement", "match_conditional_expression"}),
    boolean_operator_kinds=frozenset(),
    boolean_operator_text_kinds=frozenset({"binary_expression"}),
    class_kinds=frozenset(
        {"class_declaration", "trait_declaration", "interface_declaration", "enum_declaration"}
    ),
    supertype_clause_kinds=frozenset({"base_clause", "class_interface_clause"}),
    self_identifiers=frozenset({"$this"}),
    member_access_kinds=frozenset(
        {"member_access_expression", "member_call_expression", "nullsafe_member_access_expression"}
    ),
    assert_call_kinds=frozenset(
        {"member_call_expression", "scoped_call_expression", "function_call_expression"}
    ),
    call_kinds=frozenset(
        {
            "member_call_expression",
            "scoped_call_expression",
            "function_call_expression",
            "nullsafe_member_call_expression",
        }
    ),
    assignment_kinds=frozenset({"assignment_expression", "reference_assignment_expression"}),
    augmented_assign_kinds=frozenset({"augmented_assignment_expression"}),
    local_decl_kinds=frozenset({"function_static_declaration", "static_variable_declaration"}),
    if_kinds=frozenset({"if_statement"}),
    plain_guard_kinds=frozenset({"if_statement"}),
    block_kinds=frozenset({"compound_statement"}),
    return_kinds=frozenset({"return_statement"}),
    raise_kinds=frozenset({"throw_expression", "throw_statement"}),
    break_kinds=frozenset({"break_statement"}),
    continue_kinds=frozenset({"continue_statement"}),
    goto_kinds=_GOTO_KINDS,
    label_kinds=frozenset({"named_label_statement"}),
    yield_kinds=frozenset(
        {
            "yield_expression",
            "dynamic_variable_name",
            "global_statement",
            "global_declaration",
            "function_static_declaration",
            "reference_assignment_expression",
            "by_ref",
        }
    ),
)


# COBOL procedures are header leaves with sibling bodies, so ``cobol.py`` walks
# them; this map only marks the language as walked.
_COBOL = LanguageNodeMap(
    file_is_one_program=True,
    function_kinds=frozenset(),
    lambda_kinds=frozenset(),
    branch_kinds=frozenset(),
    loop_kinds=frozenset(),
    try_kinds=frozenset(),
    catch_kinds=frozenset(),
    switch_kinds=frozenset(),
    case_kinds=frozenset(),
    boolean_operator_kinds=frozenset(),
)


LANGUAGE_MAPS: dict[str, LanguageNodeMap] = {
    "python": _PY,
    "typescript": _TS,
    "tsx": _TS,
    # An SFC reaches the walker as a TypeScript buffer (see
    # ingestion/sfc_source.py), so the TS node map applies verbatim.
    "svelte": _TS,
    "vue": _TS,
    "astro": _TS,
    "arkts": _TS,
    # Razor reaches the walker as a C# buffer (its ``@code`` / ``@{ }``
    # regions projected by the same sfc_source seam), so the C# node map
    # applies verbatim.
    "razor": _CSHARP,
    "javascript": _JS,
    "jsx": _JS,
    "go": _GO,
    "java": _JAVA,
    "apex": _APEX,
    "rust": _RUST,
    "kotlin": _KOTLIN,
    "cpp": _CPP,
    "c": _C,
    "csharp": _CSHARP,
    "dart": _DART,
    "scala": _SCALA,
    "ruby": _RUBY,
    "shell": _SHELL,
    "perl": _PERL,
    "tcl": _TCL,
    "pascal": _PASCAL,
    "elixir": _ELIXIR,
    "fsharp": _FSHARP,
    "objectivec": _OBJC,
    "php": _PHP,
    "swift": _SWIFT,
    "cobol": _COBOL,
}


def get_language_map(language: str) -> LanguageNodeMap | None:
    """Return the node-type map for *language* or None when unsupported."""
    return LANGUAGE_MAPS.get(language)


def call_role(node: Node, lmap: LanguageNodeMap) -> str | None:
    """``"branch"``, ``"loop"`` or ``"switch"`` for a ``call`` the target-text
    sets claim as control flow, else ``None``."""
    roles = lmap.call_roles
    if not roles or node.type != "call":
        return None
    return roles.get(call_target_text(node) or "")


def is_function_def(node: Node, lmap: LanguageNodeMap) -> bool:
    """The function role's membership test, call-target gate included.

    Every site that treats a node as a function boundary (unit collection,
    the CCN walk's recursion stop, dispatch descent) asks this, so a grammar
    whose definitions share the ``call`` node type cannot leak ordinary
    calls into the role.
    """
    if node.type not in lmap.function_kinds:
        return False
    texts = lmap.function_target_texts
    return not texts or call_target_text(node) in texts


def is_class_def(node: Node, lmap: LanguageNodeMap) -> bool:
    """The class role's membership test, call-target gate included."""
    if node.type not in lmap.class_kinds:
        return False
    texts = lmap.class_target_texts
    return not texts or call_target_text(node) in texts


def is_call_branch(node: Node, lmap: LanguageNodeMap) -> bool:
    """A ``call`` node the branch target texts claim (Elixir ``if``)."""
    return call_role(node, lmap) == "branch"


def is_call_loop(node: Node, lmap: LanguageNodeMap) -> bool:
    """A ``call`` node the loop target texts claim (Elixir ``for``)."""
    return call_role(node, lmap) == "loop"


def is_call_switch(node: Node, lmap: LanguageNodeMap) -> bool:
    """A ``call`` node the switch target texts claim (Elixir ``case``)."""
    return call_role(node, lmap) == "switch"


def call_control_texts(lmap: LanguageNodeMap) -> frozenset[str]:
    """Every target text marking a call node as control flow, for the
    subtree scans that ask one question about a whole arm."""
    return lmap.branch_target_texts | lmap.loop_target_texts | lmap.switch_target_texts


# The status every surface reports for a file, or a repository, health could
# not score because no dialect covers the language.
NO_DIALECT_STATUS = "language_not_supported"

# SQL has no node map: health walks it through sqlglot (``sql_complexity``).
_WALKED_WITHOUT_A_MAP = frozenset({"sql"})


def has_health_dialect(language: str | None) -> bool:
    """Whether health measures code shape for *language* at all.

    A file in a language without one is never walked, so a score for it would
    be a mechanical 10.0 that means "nothing looked", not "this code is fine".
    Every surface that stores, averages or prints a file score asks this one
    question rather than keeping its own language list. Narrower than
    ``scope.scores_language``, which decides whether a file gets a row at all.
    """
    return bool(language) and (language in LANGUAGE_MAPS or language in _WALKED_WITHOUT_A_MAP)
