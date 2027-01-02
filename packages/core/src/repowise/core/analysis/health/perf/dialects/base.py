"""The ``PerfDialect`` plugin contract + the ``PERF_DIALECTS`` registry.

The performance pass (``complexity/perf_walk.py::_collect_perf_hits``) is
language-agnostic: every language difference lives in a ``PerfDialect``. This
mirrors the per-language plugin idiom the rest of the pipeline already uses
(``resolvers/``, ``extractors/bindings/``, ``heritage/``, ``framework_edges/``,
``workspace/extractors/http/``) — one module per language, registered in a dict,
zero edits to the orchestrator to add one.

A dialect owns the *semantic* layer the walker cannot generalise:

================================  ============================================
Member                            What it answers
================================  ============================================
``callee_root_name(node)``        ``a.b.c()`` -> ``"a"`` (the per-grammar seam)
``callee_method_name(node)``      ``x.execute()`` -> ``"execute"``
``callee_is_attribute(node)``     is the callee a member access vs a bare call?
``sink_kind(...)``                is this call an *execution sink* at an I/O
                                  boundary (db / network / fs / subprocess)?
``is_constant_loop(node)``        is this loop's bound a compile-time constant
                                  (so it is not data-dependent N+1)?
``is_string_concat(node)``        is this a ``+=`` string accumulation?
``is_async_fn(node)``             does this function carry an ``async`` modifier
                                  token (combined with ``lmap.async_function_kinds``)?
``blocking_sync_api(root, m)``    the offending name if ``root.m()`` is a known
                                  blocking sync call (sync-in-async).
``markers``                       the marker kinds this dialect can emit — lets
                                  Go add ``defer_in_loop`` and Java/Go add
                                  ``regex_compile_in_loop`` without touching the
                                  walker.
================================  ============================================

Four *optional* hooks let a language emit markers beyond the original three,
each defaulting to "no signal" so a language that does not set them is byte-for-
byte unchanged:

================================  ============================================
``loop_call_marker(root, m, n,    a loop-nested *call* that is a non-I/O marker
``list_names)``                   (``regexp.MustCompile`` / ``Pattern.compile`` ·
                                  ``sqlite3.connect`` resource construction ·
                                  ``lock.acquire`` contention ·
                                  ``big_list``-bound ``arr.includes`` membership).
``loop_stmt_marker(node,          a loop-nested *non-call statement* marker
``list_names)``                   (Go ``defer`` · C# ``lock(x){}`` · ``new
                                  HttpClient()`` resource construction · Python
                                  ``x in big_list`` membership test).
``async_blocking_member(node)``   a non-call member read that blocks in async
                                  (C# ``task.Result``).
``task_already_complete(node)``   the blocking read/call targets a task already
                                  awaited earlier in the method (C# ``.Result``
                                  after ``await Task.WhenAll(t)``), so it does
                                  not block.
``list_bound_names(root)``        names provably bound to a list literal /
                                  comprehension in this file — the gate for the
                                  ``membership_test_against_list_in_loop`` marker.
================================  ============================================

The ``list_names`` argument on the two loop-marker hooks is the frozenset
returned by :meth:`list_bound_names` (computed once per file by the walker only
when a dialect lists the membership marker); it lets a marker fire ``x in
big_list`` only when ``big_list`` is a known list, not a set/dict that membership
tests cheaply.

Every method has a safe default on :class:`BasePerfDialect`, so an unmapped
language (no entry in ``PERF_DIALECTS``) produces no perf signal at all, and a
mapped language that does not override a method gets "no signal" for that facet
rather than a wrong guess. This is the precision-first contract the whole perf
pillar depends on.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, ClassVar

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from tree_sitter import Node

    from ..loop_facts import BatchForm, LoopMagnitude, LoopSource, NotBatchable, SinkProbe

# Node types whose callee is a member access (``x.foo()``) rather than a bare
# identifier call. Covers Python ``attribute``, TS ``member_expression``, C++/
# Rust ``field_expression``, Go ``selector_expression``. Languages that need
# more (C# ``member_access_expression``) extend this; languages whose call node
# has no wrapping member-access node at all (Java ``method_invocation``)
# override :meth:`callee_is_attribute` outright.
_ATTRIBUTE_CALLEE_KINDS: frozenset[str] = frozenset(
    {"attribute", "member_expression", "field_expression", "selector_expression"}
)


# A result name that holds an error (``err``, ``fetch_error``): a loop that
# exits on it stops at the first failure, which is no first match.
_ERROR_NAME = re.compile(rb"(?:^|_)(?:err|error|exc|exception)$|(?:Err|Error)$")


class BasePerfDialect:
    """Default ``PerfDialect`` implementation — every method is "no signal".

    Language modules subclass this and override only what differs. The generic
    callee extraction here works for Python / TS / JS / Go (field-name based);
    Java and C# extend or replace it. All the *semantic* predicates default to
    "no signal" so a new language is opt-in facet by facet.
    """

    #: Language tag this dialect serves (informational; the registry is the
    #: source of truth for dispatch).
    language: str = ""

    #: Marker kinds this dialect can emit. The walker consults this before
    #: attempting each marker, so an unlisted marker's detection code never
    #: runs for this language.
    markers: frozenset[str] = frozenset()

    #: Callee node types treated as member access by :meth:`callee_is_attribute`.
    attribute_callee_kinds: frozenset[str] = _ATTRIBUTE_CALLEE_KINDS

    #: String-literal node kinds + compound-assignment node kinds for the
    #: generic :meth:`is_string_concat`. Empty -> the predicate is always False.
    string_literal_kinds: frozenset[str] = frozenset()
    aug_assign_kinds: frozenset[str] = frozenset()

    #: Sink methods that are genuine I/O boundaries but must NOT make a function
    #: a ``hot_path_sync_io`` candidate.
    #:
    #: That marker fires OUTSIDE any loop, so it only earns its keep on work
    #: whose cost is unbounded — spawning a subprocess, walking a whole tree.
    #: It was gated at 11/11 back when a dialect's ``filesystem`` kind meant
    #: essentially one call, so widening a per-language filesystem lexicon
    #: silently widens this separately-calibrated marker too. Listing the
    #: point-sized reads/writes here keeps the two decoupled: they stay real
    #: sinks for every loop-based marker (where per-iteration cost is the whole
    #: point) while a single bounded file touch in a hot function stays quiet.
    hot_path_excluded_methods: frozenset[str] = frozenset()

    # -- callee extraction (the per-grammar seam) -----------------------------

    def callee_root_name(self, call_node: Node) -> str | None:
        """Root identifier of a call's callee: ``a.b.c()`` -> 'a', ``foo()`` -> 'foo'."""
        fn = call_node.child_by_field_name("function")
        if fn is None:
            named = [c for c in call_node.children if c.is_named]
            fn = named[0] if named else None
        if fn is None:
            return None
        node = fn
        for _ in range(8):
            if node.type in ("identifier", "property_identifier", "field_identifier"):
                break
            obj = node.child_by_field_name("object") or node.child_by_field_name("value")
            if obj is None:
                named = [c for c in node.children if c.is_named]
                if not named:
                    break
                node = named[0]
            else:
                node = obj
        txt = (node.text or b"").decode("utf-8", "replace")
        return txt.split(".")[0] if txt else None

    def callee_text(self, call_node: Node) -> str:
        """The callee as written, arguments included (``session.get``); empty if unknown."""
        fn = call_node.child_by_field_name("function")
        return (fn.text or b"").decode("utf-8", "replace") if fn is not None else ""

    def callee_method_name(self, call_node: Node) -> str | None:
        """Rightmost member of the callee (``x.execute`` -> 'execute')."""
        fn = call_node.child_by_field_name("function")
        if fn is None:
            return None
        prop = (
            fn.child_by_field_name("property")
            or fn.child_by_field_name("field")
            or fn.child_by_field_name("attribute")
        )
        if prop is not None and prop.text:
            return prop.text.decode("utf-8", "replace")
        if fn.type == "identifier" and fn.text:
            return fn.text.decode("utf-8", "replace")
        ids = [c for c in fn.children if c.type == "identifier"]
        if ids and ids[-1].text:
            return ids[-1].text.decode("utf-8", "replace")
        return None

    def callee_is_attribute(self, call_node: Node) -> bool:
        """True if the callee is a member access (``x.foo()``), not a bare call."""
        fn = call_node.child_by_field_name("function")
        if fn is None:
            return False
        return fn.type in self.attribute_callee_kinds

    @staticmethod
    def is_awaited(node: Node) -> bool:
        """*node* is the operand of an ``await``, through parentheses (``await (foo())``)."""
        parent = node.parent
        while parent is not None and parent.type == "parenthesized_expression":
            parent = parent.parent
        return parent is not None and "await" in parent.type

    # -- sink classification (the lexicon) ------------------------------------

    def sink_kind(
        self,
        root: str,
        method: str,
        *,
        awaited: bool,
        is_attribute: bool,
        io_names: dict[str, str],
        has_db_import: bool,
    ) -> str | None:
        """Boundary kind (db / network / filesystem / subprocess) if this call
        is an *execution sink*, else ``None`` ("not an I/O round-trip")."""
        return None

    def shows_a_query(self, call: Node) -> bool:
        """The call's own shape is db evidence (a SQL argument, a query chain).

        Counted alongside a db import by the dialects whose DB verbs need
        evidence; ``False`` for a dialect that recognises no such shape.
        """
        return False

    def call_sink_kind(
        self, call: Node, *, awaited: bool, io_names: dict[str, str], has_db_import: bool
    ) -> str | None:
        """:meth:`sink_kind` of a call node; override when the arguments decide it."""
        return self.sink_kind(
            self.callee_root_name(call) or "",
            self.callee_method_name(call) or "",
            awaited=awaited,
            is_attribute=self.callee_is_attribute(call),
            io_names=io_names,
            has_db_import=has_db_import,
        )

    def runs_once_in_loop(self, node: Node, loop_kinds: frozenset[str]) -> bool:
        """*node*'s statement is followed in its block by one that ends the loop
        (:meth:`_ends_loop`), so it runs at most once per loop entry and is no
        per-iteration cost. ``False`` for a dialect with no
        :attr:`statement_block_kinds`."""
        if not self.statement_block_kinds:
            return False
        stmt = node
        while stmt.parent is not None and stmt.parent.type not in self.statement_block_kinds:
            if stmt.type in self.scope_kinds:  # a lambda body runs elsewhere
                return False
            stmt = stmt.parent
            if stmt.type in loop_kinds:  # an inner loop repeats it
                return False
        if stmt.parent is None or stmt.type == "switch_label":
            return False
        # A ``case`` label is tested on every dispatch, not run once.
        if stmt == stmt.parent.child_by_field_name("value"):
            return False
        return self._exit_follows(
            stmt, lambda s: self._ends_loop(s, loop_kinds), self._LOOP_BACK
        )

    def _ends_loop(self, stmt: Node, loop_kinds: frozenset[str]) -> bool:
        """*stmt* leaves every loop around it: a ``return``, a throw no ``try``
        in its scope can catch, or an unlabeled ``break`` of the only loop (not
        of a ``switch``). Ceiling: a labeled ``break`` never counts."""
        if stmt.type not in self.exit_kinds or stmt.type == "continue_statement":
            return False
        loops, in_try, breaks_loop = self._exit_context(stmt, loop_kinds)
        if not loops:
            return False
        if stmt.type == "return_statement":
            return True
        if stmt.type == "break_statement":
            return loops == 1 and breaks_loop and not stmt.named_child_count
        return not in_try

    def _exit_context(self, stmt: Node, loop_kinds: frozenset[str]) -> tuple[int, bool, bool]:
        """``(loops, in_try, breaks_loop)`` up to *stmt*'s scope: the loops around
        it, whether a ``try`` is among its ancestors, and whether the innermost
        statement a ``break`` leaves is a loop (not a ``switch``)."""
        loops, in_try, breakable = 0, False, None
        cur = stmt.parent
        while cur is not None and cur.type not in self.scope_kinds:
            if cur.type in loop_kinds or cur.type in self.switch_kinds:
                breakable = breakable or cur
                loops += cur.type in loop_kinds
            # Every grammar the gate serves spells its try ``try_*``.
            in_try = in_try or cur.type.startswith("try")
            cur = cur.parent
        return loops, in_try, breakable is not None and breakable.type in loop_kinds

    def defers_body(self, fn: Node) -> bool:
        """*fn*'s body runs when its result is iterated, not when it is called
        (a generator, or an iterator closure that takes a ``yield`` callback)."""
        return False

    def runs_in_place(self, closure: Node) -> bool:
        """*closure* runs to completion where it is written, like the loop body
        around it (``await limit(() => call())``), rather than being stored for later."""
        return False

    def runs_on_event(self, closure: Node) -> bool:
        """*closure* is a handler of a user event (``b.onclick = () => save(p)``):
        it runs when the user acts, not when the function that binds it is called."""
        return False

    # -- loop / string / async predicates -------------------------------------

    def is_constant_loop(self, node: Node) -> bool:
        """True if this loop's bound is a compile-time constant (not N+1)."""
        return False

    #: Expression node kinds that run an element once per item of an iterable
    #: (Python comprehensions); the walker asks :meth:`comprehension_header` of each.
    comprehension_kinds: frozenset[str] = frozenset()

    def comprehension_header(self, node: Node) -> Node | None:
        """The clause whose iterable runs once, when *node* (one of
        :attr:`comprehension_kinds`) runs its other children once per item
        where it is written; ``None`` otherwise.

        The walker reads an I/O call in those children as one per item
        (``io_in_loop``, and the loop entry of the cross-function walk) when no
        statement loop is around it, and nothing else: the other loop markers
        stay on statement loops. Default ``None``; the walker skips the hook
        unless a dialect overrides it.
        """
        return None

    def block_loop_body(self, node: Node) -> Node | None:
        """The per-iteration body when *node* is a call-with-block the language
        counts as a loop (Ruby ``items.each do |x| ... end``), else ``None``.

        The shared answer to combinator/block iteration: languages whose real
        loop idiom is a method call taking a block (Ruby ``.each``/``.map``,
        and later Scala ``.foreach``, Kotlin ``forEach``, Dart ``forEach``)
        override this to return the block node when the callee is a known
        full-iteration combinator AND a block argument is present. The walker
        then treats the call as a loop whose body is exactly the returned
        node — the receiver and arguments still run once, mirroring the
        loop-BODY scoping rule for native loops. Only *statically certain*
        iteration counts: a combinator without an inline block (``.map(&:f)``)
        returns ``None`` because there is no per-iteration body to scan.

        Default ``None`` — a dialect that does not override this is
        byte-for-byte unchanged (the walker skips the hook entirely unless it
        is overridden).
        """
        return None

    def loop_body(self, node: Node) -> Node | None:
        """The per-iteration body of a *native* loop node (the counterpart of
        :meth:`block_loop_body` for grammars that spell loops as statements).

        Only the body runs per iteration — a ``for x in <iterable>`` header runs
        once — so the walker raises ``loop_depth`` for exactly this child. The
        default is the ``body`` field, which every grammar the perf pass serves
        labels except tree-sitter-kotlin (whose ``for_statement`` /
        ``while_statement`` block is an unlabeled child). A dialect whose grammar
        does not label the field overrides this; returning ``None`` keeps the
        walker's conservative fallback (every child counts as body), so a
        language that does not override it is byte-for-byte unchanged.
        """
        return node.child_by_field_name("body")

    def is_iteration_loop(self, node: Node) -> bool:
        """True if this loop iterates a *collection* (a data multiplier), rather
        than spinning a cursor (``while (hasMore)`` / ``for (;;)``).

        The precision lever for the nested-loop markers: only when the OUTER
        loop multiplies over a collection is an inner I/O sink genuinely O(n*m).
        A pagination ``while`` cursor wrapping an inner ``for ... of chunk`` is
        ``io_in_loop``, not a nested round-trip explosion.
        Default ``True`` — a language that does not distinguish keeps today's
        behavior byte-for-byte; TS/JS overrides this to exclude ``while`` /
        C-style ``for`` cursors.
        """
        return True

    @staticmethod
    def _dotted_path(node: Node | None) -> str | None:
        """The text of *node* if it is a stable dotted path (``items`` /
        ``self.items`` / ``a.b.c``) with no call / subscript / index, else None.

        Lets the same-collection ``nested_loop_quadratic`` gate compare two
        loops iterating ``self.items`` — not only bare locals — while excluding
        ``get_items()`` / ``rows[i]`` which are not stable identities."""
        if node is None or node.text is None:
            return None
        txt = node.text.decode("utf-8", "replace")
        if not txt or not (txt[0].isalpha() or txt[0] == "_"):
            return None
        return txt if all(c.isalnum() or c in "_." for c in txt) else None

    def loop_iterable_name(self, node: Node) -> str | None:
        """Bare identifier this loop iterates over (``for x in items`` -> 'items'),
        or ``None`` when it is not a simple name.

        The gate for the same-collection ``nested_loop_quadratic`` shape: two
        nested loops over the SAME named collection are an all-pairs O(n^2) site
        (the high-precision shape that replaces raw nesting depth). Default
        ``None`` so a language that does not override it never fires the shaped
        marker. Precision-first by construction.
        """
        return None

    def is_chunked_loop(self, node: Node) -> bool:
        """True when this loop walks its data a chunk at a time (already batched)."""
        return False

    def iterable_node(self, node: Node) -> Node | None:
        """The expression a for-each loop evaluates once before its first pass, or
        ``None`` (the default, and any loop whose header runs every pass).

        A call inside it runs once per *enclosing* loop pass, not once per pass of
        this loop, so loop facts attribute it to the loop around this one.
        """
        return None

    @staticmethod
    def _steps_by_chunk(update: Node | None) -> bool:
        """``i += 100`` / ``i += BATCH``: a counter that advances more than one at a time."""
        if update is None or not any(c.type == "+=" for c in update.children):
            return False
        step = update.child_by_field_name("right")
        if step is not None and step.type == "expression_list":  # Go wraps the right side
            step = step.named_children[0] if step.named_child_count == 1 else None
        if step is None:
            return False
        if step.type == "identifier":
            return True
        try:
            return step.type in ("number", "int_literal", "decimal_integer_literal") and float(
                (step.text or b"").decode().replace("_", "")
            ) != 1
        except ValueError:
            return False

    # -- promotion facts (perf/loop_facts.py); ``None`` means "not settled" ----

    # The grammar's ``await <expr>`` node, and the key-hop node kinds with the
    # field naming their receiver (``r.id`` / ``r["id"]``).
    await_kind: str = ""
    key_hops: ClassVar[dict[str, str]] = {}
    # Statements that bind a name (kind -> field holding the target), nodes that
    # run their child conditionally, statements that leave an iteration early,
    # and scopes whose body does not run as part of the loop.
    binding_fields: ClassVar[dict[str, str]] = {}
    branch_kinds: frozenset[str] = frozenset()
    exit_kinds: frozenset[str] = frozenset()
    scope_kinds: frozenset[str] = frozenset()
    # Statements a ``break`` leaves without leaving the loop around them.
    switch_kinds: frozenset[str] = frozenset()
    # Nodes whose children are statements run in order (a block, a case body):
    # where :meth:`runs_once_in_loop` looks for a later exit. Empty = no gate.
    statement_block_kinds: frozenset[str] = frozenset()
    # Whether a call :meth:`runs_once_in_loop` names is left out of the findings.
    # Off, it is still reported and only :meth:`not_batchable` reads the answer.
    drops_run_once_calls: bool = True
    # Jumps that start the next pass before a later exit is reached.
    _LOOP_BACK = frozenset({"continue_statement", "goto_statement"})
    # Methods that grow a sequence in call order (``append`` / ``push``).
    sequence_appends: frozenset[str] = frozenset()

    def loop_source(self, loop: Node, probe: SinkProbe) -> LoopSource | None:
        """What the loop's iterable is and whether it grows with data or has a
        fixed small bound, or ``None`` when the syntax settles neither."""
        return None

    def loop_magnitude(self, loop: Node, probe: SinkProbe) -> LoopMagnitude | None:
        source = self.loop_source(loop, probe)
        return source.magnitude if source is not None else None

    # The exits that end the loop early (``continue`` and a raise do not stop at a hit).
    _STOPPING_EXITS = frozenset({"break_statement", "return_statement"})

    def not_batchable(
        self, call: Node, loop: Node, loop_kinds: frozenset[str]
    ) -> NotBatchable | None:
        """Why *call*, made once per pass of *loop*, cannot become one batch.

        ``first_match``: an exit that ends the loop reads the call's result, so
        later iterations run only while earlier calls miss. ``turn_loop``: the
        call (or the loop's condition) reads a name the body binds from an
        earlier call's result. ``None`` when neither is shown; a dialect that
        names no binding statements never claims either.
        """
        if not self.binding_fields:
            return None
        body = self.loop_body(loop) or loop
        # Only the call's own result says it answered; a local derived from it
        # (``ok = check(r)``) may test something else, and an error it returned
        # (``if err != nil { return err }``) stops at a failure, not a match.
        answered = {n for n in self._result_names(call, body) if not _ERROR_NAME.search(n)}
        if self._stops_at_hit(call, loop, body, answered, loop_kinds):
            return "first_match"
        results = self._result_names(call, body, hops=2)
        # A sequence the results are appended to carries them into the next turn
        # (``messages.append(reply)``); capping it (``len(out) >= n``) is no hit.
        results |= self._appended_to(call, body, results)
        condition = loop.child_by_field_name("condition")
        carried = self._reads(call, results) or (
            condition is not None and self._reads(condition, results)
        )
        return "turn_loop" if carried else None

    def asks_collaborator(self, call: Node, loop: Node) -> bool:
        """*call* goes to the element of *loop* itself, which is one of several
        implementations (a provider, a listener), not a row of data."""
        return False

    def _bound_by(self, node: Node) -> tuple[Node | None, Node | None]:
        """``(target, value)`` of a binding statement that is not a loop header."""
        field = self.binding_fields.get(node.type)
        if field is None or "for" in node.type:
            return None, None
        value = node.child_by_field_name("right") or node.child_by_field_name("value")
        return node.child_by_field_name(field), value

    def _texts(self, target: Node) -> set[bytes]:
        """Names a binding target stores to: ``rec.x`` as a whole, else its identifiers."""
        if target.type in self.key_hops:
            return {target.text or b""}
        if target.child_by_field_name("function") is not None:
            # ``groups.setdefault(k, []).append(x)`` grows what the call returns, not ``k``.
            return set()
        return {n.text for n in self._walk(target) if n.type == "identifier" and n.text}

    def _reads(self, node: Node, names: set[bytes]) -> bool:
        """*node* reads one of *names*: a bare name, or a whole ``rec.x``."""
        return bool(names) and any(
            n.text in names
            for n in self._walk(node)
            if n.type == "identifier" or n.type in self.key_hops
        )

    def _result_names(self, call: Node, body: Node, hops: int = 0) -> set[bytes]:
        """Names the body binds from *call*'s result, then *hops* steps through
        locals that read them (``cursor = page.next`` carries a page to the next turn)."""
        bindings = [
            (target, value)
            for node in self._walk(body, prune=self.scope_kinds)
            for target, value in (self._bound_by(node),)
            if target is not None and value is not None
        ]
        names = {
            t for target, value in bindings if self._within(value, call) for t in self._texts(target)
        }
        for _ in range(hops):
            names |= {
                t
                for target, value in bindings
                if self._reads(value, names)
                for t in self._texts(target)
            }
        return names

    def _appended_to(self, call: Node, body: Node, results: set[bytes]) -> set[bytes]:
        """Sequences the body appends *call* or its results to."""
        names: set[bytes] = set()
        for node in self._walk(body, prune=self.scope_kinds):
            if self.callee_method_name(node) not in self.sequence_appends:
                continue
            fn = node.child_by_field_name("function")
            receiver = fn.child_by_field_name("object") if fn is not None else None
            args = node.child_by_field_name("arguments")
            if receiver is None or args is None:
                continue
            if self._within(args, call) or self._reads(args, results):
                names |= self._texts(receiver)
        return names

    def _stops_at_hit(
        self, call: Node, loop: Node, body: Node, results: set[bytes], loop_kinds: frozenset[str]
    ) -> bool:
        """An exit that ends *loop* returns the call's result, or the branch it
        sits in directly tests it; a test further out guards more than the exit."""
        for exit_node in self._walk(body, prune=self.scope_kinds):
            if exit_node.type not in self._STOPPING_EXITS:
                continue
            if exit_node.type == "break_statement" and not self._breaks(
                exit_node, loop, loop_kinds
            ):
                continue
            if self._within(exit_node, call) or self._reads(exit_node, results):
                return True
            condition = self._exit_condition(exit_node, body)
            if condition is not None and (
                self._within(condition, call) or self._reads(condition, results)
            ):
                return True
        return False

    def _exit_condition(self, exit_node: Node, body: Node) -> Node | None:
        """The condition of the nearest branch around *exit_node* inside *body*."""
        cur = exit_node.parent
        while cur is not None and cur != body:
            # Python's ``elif`` tests its own condition, not the ``if``'s.
            if cur.type in self.branch_kinds or cur.type == "elif_clause":
                return cur.child_by_field_name("condition")
            cur = cur.parent
        return None

    def _breaks(self, exit_node: Node, loop: Node, loop_kinds: frozenset[str]) -> bool:
        """A ``break`` that leaves *loop* itself, not a nested loop or ``switch``."""
        cur = exit_node.parent
        while cur is not None and cur != loop:
            if cur.type in loop_kinds or cur.type in self.switch_kinds:
                return False
            cur = cur.parent
        return cur is not None

    def batch_form(self, sink: Node, loop: Node, probe: SinkProbe) -> BatchForm | None:
        """The bulk counterpart of *sink* when its only varying key is the loop's element."""
        return None

    def concurrency_bound(self, sink: Node, loop: Node) -> str | None:
        """The semaphore or limiter *sink* already runs under inside the loop body."""
        return None

    @staticmethod
    def _walk(node: Node, prune: frozenset[str] = frozenset()) -> Iterator[Node]:
        """*node*'s subtree, not descending below node kinds in *prune*."""
        stack = [node]
        while stack:
            cur = stack.pop()
            yield cur
            if cur.type not in prune or cur == node:
                stack.extend(cur.children)

    @classmethod
    def _exit_follows(
        cls, stmt: Node, is_exit: Callable[[Node], bool], jumps: frozenset[str]
    ) -> bool:
        """A later statement in *stmt*'s block ends the loop (*is_exit*), and
        neither *stmt* (``if call(): continue``) nor a statement before the exit
        holds a jump (*jumps*, e.g. ``continue``) that could loop back first.
        Then *stmt* runs at most once per loop entry."""
        between: list[Node] = [stmt]
        nxt = stmt.next_named_sibling
        while nxt is not None and not is_exit(nxt):
            between.append(nxt)
            nxt = nxt.next_named_sibling
        # Most blocks hold no exit, so the subtree walk only runs when one does.
        return nxt is not None and not any(
            n.type in jumps for s in between for n in cls._walk(s)
        )

    @staticmethod
    def _grows(magnitude: LoopMagnitude | None) -> LoopMagnitude | None:
        """A projection of a growing source grows; nothing else carries through it."""
        return magnitude if magnitude == "grows_with_data" else None

    @staticmethod
    def _within(container: Node, node: Node) -> bool:
        return container.start_byte <= node.start_byte and node.end_byte <= container.end_byte

    def _is_key_of(self, node: Node, ref: Node) -> bool:
        """*node* is the loop element *ref* itself, or one hop into it (``r.id``, ``r["id"]``)."""
        if node == ref:
            return True
        field = self.key_hops.get(node.type)
        return field is not None and node.child_by_field_name(field) == ref

    def _reads_loop_local(self, sink: Node, body: Node) -> bool:
        """*sink* reads a name the loop body binds, so its key is not the element alone."""
        bound: set[bytes | None] = set()
        for node in self._walk(body, prune=self.scope_kinds):
            field = self.binding_fields.get(node.type)
            target = node.child_by_field_name(field) if field else None
            # ``rec.x = ...`` / ``seen[k] = ...`` mutate a value; they bind no name.
            if target is not None and target.type not in self.key_hops:
                bound.update(n.text for n in (target, *target.children) if n.type == "identifier")
        return any(n.type == "identifier" and n.text in bound for n in self._walk(sink))

    def _unconditional(self, sink: Node, body: Node) -> bool:
        """*sink* runs on every iteration: no branch around it, no early exit in the body."""
        cur = sink.parent
        while cur is not None and cur != body:
            if cur.type in self.branch_kinds:
                return False
            cur = cur.parent
        return not any(n.type in self.exit_kinds for n in self._walk(body, prune=self.scope_kinds))

    def _exits_early(self, body: Node) -> bool:
        """An iteration can end the loop, so fanned out, the iterations it skips would run."""
        return any(
            n.type in self.exit_kinds and n.type != "continue_statement"
            for n in self._walk(body, prune=self.scope_kinds)
        )

    def _builds_in_order(self, body: Node) -> bool:
        """The body appends to a sequence or yields, so what it builds follows the
        loop's key order, which one bulk read does not keep."""
        stack = [body]
        while stack:
            node = stack.pop()
            if "yield" in node.type or (
                node.child_by_field_name("function") is not None
                and self.callee_method_name(node) in self.sequence_appends
            ):
                return True
            # A closure that runs in place is part of the body; any other one runs later.
            if node == body or node.type not in self.scope_kinds or self.runs_in_place(node):
                stack.extend(node.children)
        return False

    def _only_io_in_body(self, sink: Node, body: Node, probe: SinkProbe) -> bool:
        """*sink* is the loop body's only I/O sink and its only await.

        Any other one could write what the batched read would have read first.
        Ceiling: a helper call that does I/O out of sight is not seen.
        """
        own = sink
        while own.parent is not None and own.parent.type == "parenthesized_expression":
            own = own.parent
        if own.parent is not None and own.parent.type == self.await_kind:
            own = own.parent
        for node in self._walk(body):
            if self._within(own, node):
                continue
            if node.type == self.await_kind and node.is_named:
                return False
            if node.child_by_field_name("function") is not None and probe(node) is not None:
                return False
        return True

    def is_string_concat(self, node: Node) -> bool:
        """True if *node* is a ``+=`` accumulation onto a string."""
        if not self.aug_assign_kinds or node.type not in self.aug_assign_kinds:
            return False
        if not any(c.type == "+=" for c in node.children):
            return False
        return self._rhs_is_stringish(node)

    def binds_name(self, node: Node, name: bytes) -> bool:
        """True when *node* is a statement that (re)binds *name* — a fresh local
        declaration or a plain (non-compound) assignment.

        The one grammar-specific question inside :meth:`resets_per_iteration`;
        default ``False`` so a dialect that does not override it never claims a
        reset (and therefore never suppresses a finding).
        """
        return False

    def resets_per_iteration(self, node: Node, name: bytes, loop_kinds: frozenset[str]) -> bool:
        """True when *name* is re-bound inside the body of the loop enclosing
        *node*, so a ``+=`` onto it accumulates within ONE iteration only.

        The top ``string_concat_in_loop`` false positive in every language
        surveyed so far: an accumulator declared fresh each pass (``var s = "";
        s += part; out.append(s)``) is bounded per iteration, not the O(n^2)
        rebuild the marker means. Traversal lives here — walk out to the nearest
        enclosing loop (native or block-iteration), then scan its body — and the
        per-grammar "does this statement bind the name" question is delegated to
        :meth:`binds_name`.

        NB: the Python, Ruby and Dart dialects each carry an older bespoke
        version of this guard, predating the hook; they are left as-is rather
        than retrofitted, since each is tuned against its own validated corpus.
        """
        cur = node.parent
        loop: Node | None = None
        for _ in range(32):
            if cur is None:
                break
            if cur.type in loop_kinds or self.block_loop_body(cur) is not None:
                loop = cur
                break
            cur = cur.parent
        if loop is None:
            return False
        body = self.block_loop_body(loop) or self.loop_body(loop) or loop
        stack = [body]
        while stack:
            n = stack.pop()
            if self.binds_name(n, name):
                return True
            stack.extend(n.children)
        return False

    def _rhs_is_stringish(self, node: Node) -> bool:
        """True if an augmented-assignment's RHS is provably string-typed.

        Precision-first: only a string/template literal directly on the RHS (or
        as an operand of a ``+`` on the RHS) counts. ``s += chunk`` where
        ``chunk`` is an opaque variable is NOT flagged.
        """
        right = node.child_by_field_name("right")
        if right is None:
            return False
        kinds = self.string_literal_kinds
        if right.type in kinds:
            return True
        if right.type in ("binary_operator", "binary_expression"):
            return any(c.is_named and c.type in kinds for c in right.children)
        return False

    def is_async_fn(self, node: Node) -> bool:
        """True if a function node carries an ``async`` modifier token.

        Combined by the walker with ``lmap.async_function_kinds`` (the
        dedicated async node types). The default sniffs for a child of *type*
        ``async`` — the shape Python (``async def`` is a ``function_definition``
        with an ``async`` child) and TS/JS (``async`` arrow/function) both use.
        Languages whose async marker is a modifier *token text* rather than a
        node type (C# ``async``) override this.
        """
        return any(c.type == "async" for c in node.children)

    def blocking_sync_api(self, root: str, method: str) -> str | None:
        """The offending API name if ``root.method`` is a known blocking sync
        call that stalls an event loop inside an async function, else ``None``."""
        return None

    # -- optional extra-marker hooks (default: no signal) ---------------------

    def loop_call_marker(
        self, root: str, method: str, node: Node, list_names: frozenset[str]
    ) -> str | None:
        """Marker kind for a loop-nested *call* that is not an I/O sink.

        Used for ``regex_compile_in_loop`` (``Pattern.compile`` /
        ``regexp.MustCompile`` recompiled every iteration), the per-iteration
        heavy-client construction ``resource_construction_in_loop``
        (``sqlite3.connect`` / ``boto3.client``), the lock-contention
        ``lock_in_loop`` (``lock.acquire`` / ``mu.Lock``), and the JS/TS
        ``arr.includes`` form of ``membership_test_against_list_in_loop`` (gated
        on ``root in list_names``). Default ``None``.
        """
        return None

    def bare_call_marker(self, root: str, method: str, node: Node) -> str | None:
        """Marker kind for a *call* that is its own iteration construct, so it is
        a perf smell at ANY loop depth (not only inside an outer loop).

        Used for ``array_spread_in_reduce`` (``arr.reduce((a,x)=>[...a,x], [])``
        rebuilds the accumulator every step -> O(n^2)): the ``.reduce`` IS the
        loop, so unlike :meth:`loop_call_marker` this fires without an enclosing
        loop. Default ``None`` so a language that does not override it is
        byte-for-byte unchanged.
        """
        return None

    def loop_iterable_call_marker(self, node: Node) -> str | None:
        """Marker kind for a loop whose *iterable expression is itself a call*.

        Used for ``pandas_iterrows_in_loop`` (``for _, row in df.iterrows()``):
        the offending call sits in the loop HEADER, so it runs once and the body
        :meth:`loop_call_marker` (loop_depth >= 1) never sees it. This hook is
        handed the loop node itself, so the dialect inspects the iterable and
        fires regardless of nesting depth (``iterrows`` is O(n)-boxing slow on
        its own, not only when nested). Default ``None`` so a language that does
        not override it is byte-for-byte unchanged.
        """
        return None

    def loop_stmt_marker(self, node: Node, list_names: frozenset[str]) -> str | None:
        """Marker kind for a loop-nested *non-call statement* node.

        Used for Go ``defer_in_loop`` (a ``defer`` inside a loop leaks the
        deferred handle until the enclosing function returns), C# ``lock(x){}``
        / Java ``synchronized`` blocks (``lock_in_loop``), constructor nodes the
        language does not route through ``call_kinds`` (TS ``new PrismaClient``
        / C# ``new HttpClient`` -> ``resource_construction_in_loop``), and the
        Python ``x in big_list`` comparison form of
        ``membership_test_against_list_in_loop`` (gated on ``list_names``).
        Default ``None``.
        """
        return None

    def list_bound_names(self, root: Node) -> frozenset[str]:
        """Names provably bound to a *list* in this file (literal / comprehension
        / ``list(...)`` / ``sorted(...)``).

        The precision gate for ``membership_test_against_list_in_loop``: an
        ``x in name`` test is O(n) per probe only when ``name`` is a list — a set
        or dict membership test is O(1) and must not fire. Precision-first: only
        bindings whose RHS is *provably* a list count, so an opaque
        ``name = build()`` never enables the marker. Default: empty (the marker
        cannot fire for a language that does not override this).
        """
        return frozenset()

    def awaits_in_loop_allowed(self, source: bytes) -> frozenset[int]:
        """1-indexed lines where the source states that awaiting inside a loop is
        intended (a lint suppression naming that rule). Default: none."""
        return frozenset()

    def async_blocking_member(self, node: Node) -> str | None:
        """The offending name if *node* is a non-call member read that blocks
        the event loop inside an async function (C# ``task.Result``), else
        ``None``. The call forms (``.Wait()`` / ``.GetResult()``) go through
        :meth:`blocking_sync_api` instead. Default ``None``.
        """
        return None

    def task_already_complete(self, node: Node) -> bool:
        """True if the blocking ``node`` (a ``blocking_sync_api`` call or an
        ``async_blocking_member`` read) targets a task that is provably complete
        because it was awaited earlier in the same method. Default ``False``.
        """
        return False

    def zero_timeout_wait(self, node: Node) -> bool:
        """True if the blocking ``node`` passes a zero timeout, so it cannot
        actually stall the caller. Used for the C# ``Wait(0)`` /
        ``Wait(TimeSpan.Zero)`` poll. Default ``False``.
        """
        return False

    def unbounded_read_bound_methods(self) -> frozenset[str]:
        """Method names anywhere in a chain that prove a DB read is bounded.

        Default empty: a language that does not override this never scans
        for ``unbounded_read_reduced_in_memory`` (v1 is Python-only).
        """
        return frozenset()

    def read_key_column(self, call: Node, anchor: Node) -> str | None:
        """The column *call* filters a read to a set of input keys on
        (``Model.col.in_(ids)``), so the read scales with the keys, not the
        table. Values a name holds are read as bound before *anchor*.
        Default ``None``: a language that names no key filter."""
        return None

    # Functions that ARE a lock acquisition, and the header of an unbounded
    # retry loop in this language. A spin loop inside such a function is how the
    # lock gets taken (tryLock retry, CAS spin): there is nothing to hoist. Both
    # default empty, so a language that sets neither changes nothing.
    lock_acquire_functions: frozenset[str] = frozenset()
    spin_loop_header: re.Pattern[str] | None = None

    def is_lock_acquire_spin(self, func: str | None, loop: Node) -> bool:
        """True when *loop* is an unbounded spin loop inside a lock-acquiring *func*."""
        if self.spin_loop_header is None or (func or "").lower() not in self.lock_acquire_functions:
            return False
        head = (loop.text or b"")[:64].decode("utf-8", "replace")
        return bool(self.spin_loop_header.match(head))

    def is_lock_scope(self, node: Node) -> bool:
        """True if *node* opens a block-scoped held-lock region.

        The walker tracks a ``lock_depth`` analogous to ``loop_depth`` so the
        ``blocking_io_under_lock`` marker can fire on an I/O sink reached while a
        lock is held. Only unambiguous *block* constructs qualify — C#
        ``lock (x) { ... }`` and Java ``synchronized (x) { ... }`` — where the
        held region is exactly the node's body. Acquire/release *pairs*
        (``lock.acquire()`` … ``lock.release()``) are not block-scoped and are
        deliberately out of scope here (no held-region node to bound), so this
        defaults to ``False`` and a language that does not override it produces
        no lock-scope signal. Precision-first by construction.
        """
        return False

    def bare_statement_call(self, node: Node) -> Node | None:
        """The call site inside *node*, a ``LanguageNodeMap.bare_call_wrapper_kinds``
        statement wrapper, if this particular statement is a parenless call --
        else ``None``.

        Only relevant to a grammar where a call with no arguments can omit its
        parentheses (Pascal's ``Q.Open;``), so the call site is not any
        ``call_kinds`` node at all but a bare identifier/member-access sitting
        directly in statement position. The SAME wrapper shape holds other
        non-call statements too (Pascal's bare ``Exit;`` / ``inherited;``), so
        this has to tell them apart, not just unwrap unconditionally.

        Default ``None`` -- a language with no such wrapper in
        ``bare_call_wrapper_kinds`` never reaches this hook, and one that maps
        the field but returns ``None`` here for a given node just means "this
        statement is not a call."
        """
        return None


# The registry, populated by ``dialects/__init__.py`` from each language module.
# Keyed by ``LanguageTag``; a missing key ⇒ the perf pass is silent for that
# language (no dialect = no signal).
PERF_DIALECTS: dict[str, BasePerfDialect] = {}
