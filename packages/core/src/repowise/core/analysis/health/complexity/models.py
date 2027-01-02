"""Walker output schema — the dataclasses ``walk_file`` produces.

Pure data, no logic. Each type is consumed by a specific biomarker or by
the health engine; see the per-class docstrings for the downstream reader.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..asserts.oracle_reach import OracleReach
    from ..dataflow.slice import FunctionFacts
    from ..perf.loop_facts import LoopFacts


@dataclass
class ConditionComplexity:
    """One control-flow condition with its boolean-operator count.

    Emitted by the walker as a side-channel to ``FunctionComplexity``;
    does not affect CCN or cognitive complexity. Consumed by the
    ``complex_conditional`` biomarker.
    """

    line: int  # 1-indexed start line of the enclosing construct
    operator_count: int
    enclosing_construct: str  # "if" | "while" | "for" | "ternary" | "case"
    # One operator kind and no negation (``a || b || c``): a list, not a knot.
    flat_chain: bool = False


@dataclass
class FunctionComplexity:
    """Per-function metrics produced by the walker."""

    name: str
    start_line: int  # 1-indexed
    end_line: int  # 1-indexed
    ccn: int
    max_nesting: int
    cognitive: int
    nloc: int  # non-blank lines inside the body
    # Number of top-level body sub-blocks whose internal nesting reached
    # ≥ 2 — used by ``repeated_nesting``. A flat function has 0 bumps.
    bumps: int = 0
    # Number of declared parameters on the function signature — used by
    # ``primitive_obsession``. Counted via the tree-sitter ``parameters``
    # field; 0 when the language lacks an explicit list or extraction fails.
    param_count: int = 0
    # Of those, the ones that declare a type, and the ones among them declared
    # as a scalar or a string; untyped parameters are in neither. With the two
    # flags below, read only by ``primitive_obsession``. ``complexity/signature.py``.
    typed_param_count: int = 0
    primitive_param_count: int = 0
    # Of ``param_count``, the ones a framework binds by annotation
    # (``@PathVariable``); they are in neither count above.
    bound_param_count: int = 0
    # Of ``param_count``, the ones every call site must pass by name (Python
    # parameters after ``*`` or ``*args``, Dart ``{named}`` parameters).
    keyword_only_param_count: int = 0
    # Of ``param_count``, Kotlin and Scala ones with a default value, which
    # call sites leave out or pass by name.
    defaulted_param_count: int = 0
    # A constructor, by node kind, conventional name, or its type's name.
    is_constructor: bool = False
    # The parameter list is set by another declaration (an override, an
    # interface or trait implementation, a native binding, a CLI command).
    signature_fixed: bool = False
    # Per-condition boolean-operator counts collected during the walk.
    # Empty when no branch/loop carries compound boolean expressions.
    complex_conditions: list[ConditionComplexity] = None  # type: ignore[assignment]
    # Runs of ≥2 consecutive assertion statements within the body, each
    # ``(start_line, end_line, count)``. Populated only for languages whose
    # ``LanguageNodeMap`` opts into assertion detection (``assert_kinds`` /
    # ``assert_call_kinds``). Consumed by the test-quality biomarkers.
    assertion_blocks: list[tuple[int, int, int]] = None  # type: ignore[assignment]
    # Every assertion statement in the body, runs or not. Same per-language
    # opt-in as ``assertion_blocks``.
    assertion_count: int = 0
    # Mock verifications in the body, counted apart from ``assertion_count``.
    # Why they are separate: ``asserts/lexicon.py``.
    verification_count: int = 0
    # ``raise`` / ``throw`` statements this body checks with, taken from the
    # node map's ``raise_kinds`` -- which is a CFG-terminator mapping, so it is
    # Rust's ``?`` there rather than a throw; harmless while the reader ships
    # four languages, load-bearing if that widens. 0 for a language with no
    # assertion opt-in, like the counts above. Excludes an abstract stub
    # (``asserts/lexicon.STUB_EXCEPTIONS``), a bare re-raise, and anything in a
    # nested function or lambda: a callable handed to the code under test to
    # make *it* fail is not this body's oracle. A
    # hand-rolled oracle -- ``if (!ok) throw new Error(...)`` -- fails its test
    # exactly as an assertion does, but no assertion vocabulary names it. Kept
    # in its own field rather than folded into ``assertion_count`` because that
    # count is calibrated and this one is not: only ``assertion_free_test`` and
    # the oracle resolution behind it read this, and both read it as a
    # boolean. Counted wherever the traversal reaches one rather than at block
    # level, so an unbraced ``if (x) throw ...`` guard is seen.
    raise_count: int = 0
    # Mock-setup statements in the body, decorators included. 0 for a language
    # with no entry in ``analysis/health/mocks/lexicon.py``.
    mock_setup_count: int = 0
    # True when this function is a test case its framework would run, as
    # opposed to a helper or fixture beside it. ``complexity/test_case.py``.
    is_test_case: bool = False
    # Every name called in this function's body, lowercased, **including**
    # nested function bodies -- where it parts company with the counts above,
    # which stop at one. A nested function has an entry of its own, but a test
    # that hands an inline helper to something else never calls it by name, so
    # stopping would put the helper's calls out of the test's reach. Empty for
    # a language with no assertion
    # vocabulary row, because it rides on that traversal. It answers one
    # question: did this function hand its work to something else in the file?
    called_names: frozenset[str] = frozenset()
    # The subset of ``called_names`` whose call site carried no receiver.
    # ``checkOk()`` is in it, ``harness.checkOk()`` is not. Read only by the
    # cross-file oracle pass, which pairs a name with a file-scoped call edge:
    # a qualified call names a method on something else that happens to share
    # the name, and pairing it with the file's edge would let one delegating
    # test license every same-named call beside it. It widened with
    # ``called_names``, so a name may now come from a nested body -- which is
    # a suppression path, and means a registered-but-never-invoked callback
    # contributes. In the direction that lane already errs.
    bare_called_names: frozenset[str] = frozenset()
    # CCN points of the largest top-level ``switch`` / ``match`` / same-subject
    # ``if`` chain, over ``ccn``, to two decimals. Near 1.0 the function is
    # one dispatch on one value. At ``DISPATCH_SHARE`` and above the size and
    # complexity markers judge the function outside it. ``complexity/dispatch.py``.
    dispatch_share: float = 0.0
    # CCN points inside that dispatch's heaviest arm, its own case point not
    # counted: a switch of one-line cases has 0.
    dispatch_arm: int = 0
    # CCN points of early-exit guards (Go ``if err != nil { return err }``, C
    # ``if (rc) goto cleanup;``, shell ``cmd || die``, plain ``if (!x)
    # return;``) past the first of each run. The complexity markers count a
    # run once. ``complexity/dispatch.py``.
    exit_guards: int = 0
    # The same for guarded copies (``if (m.containsKey(k)) o.f = m.get(k);``).
    copy_guards: int = 0
    # Calls on the terminal (print, prompt, console, stdout) over all calls in
    # the body, nested bodies included, to two decimals. ``complexity/terminal.py``.
    terminal_share: float = 0.0
    # True when the declaration is marked deprecated or the body's top level
    # issues a deprecation warning. ``complexity/deprecation.py``.
    deprecated: bool = False
    # True when the body returns at once behind, or sits wholly inside, a
    # module constant that is ``False`` in this file. ``complexity/gating.py``.
    gated_off: bool = False
    # True when the function is Rust test-only code in any file: it carries
    # ``#[test]`` (or a kin) or sits in a ``#[cfg(test)]`` item
    # (``FileComplexity.rust_test_line_ranges``). A production file's inline
    # tests are test code, though the file's origin is production.
    test_code: bool = False
    # 1-indexed (start, end) lines of the first block that reaches
    # ``max_nesting``, when the function nests at all: the concrete place to
    # start flattening it. ``cyclomatic._walk_function_body``.
    deepest_block: tuple[int, int] | None = None
    # Whole-function facts (awaits, yields, receiver, early exits), stored per
    # function symbol by the health writer. ``dataflow.slice.function_facts``;
    # None means not computed (a language with no map, or a failed read).
    facts: FunctionFacts | None = None
    # Of ``nloc``, the lines holding only JSX markup or literal data. ``complexity/markup.py``.
    markup_nloc: int = 0
    # The normalized body's digest and token count (``analysis.symbol_body``)
    # over this walk's span (decorators excluded), stored so a later walk can
    # tell the same body under a new name or path. Compare it only with other
    # walk digests. None where the file yields no token rows.
    body_digest: str | None = None
    body_tokens: int | None = None
    # ``(callee, line)`` of each value built as an eager ``setdefault`` default
    # (``perf.eager_defaults``), stored per function symbol; Python only.
    eager_defaults: tuple[tuple[str, int], ...] = ()

    def __post_init__(self) -> None:
        if self.complex_conditions is None:
            self.complex_conditions = []
        if self.assertion_blocks is None:
            self.assertion_blocks = []

    def stored_metrics(self) -> dict[str, int | None]:
        """The size measures the ``function_facts`` store keeps for this function.

        ``params`` is ``None`` for 0: the walk counts 0 both for no parameters
        and for a list it could not find, and the store keeps unknown as NULL.
        """
        return {
            "ccn": self.ccn,
            "nloc": self.nloc,
            "params": self.param_count or None,
            "max_nesting": self.max_nesting,
        }

    def fact_row(self, symbol_id: str) -> dict[str, Any]:
        """This function's ``function_facts`` row, keyed on its graph *symbol_id*:
        what ``write_function_facts`` stores and ``stored_fact_row`` reads back."""
        facts = self.facts
        return {
            "symbol_id": symbol_id,
            "awaits": facts.awaits if facts else None,
            "is_generator": facts.is_generator if facts else None,
            "uses_receiver": facts.uses_receiver if facts else None,
            "receiver_assigns": facts.receiver_assigns if facts else None,
            "receiver_assigns_known": (facts.receiver_assigns is not None if facts else None),
            "early_exits": facts.early_exits if facts else None,
            **self.stored_metrics(),
            "body_digest": self.body_digest,
            "body_tokens": self.body_tokens,
            "eager_defaults": self.eager_defaults,
        }


@dataclass
class CohesionGroup:
    """One LCOM4 connected component within a class.

    A cluster of methods that share instance state (a field or a
    method-call edge), plus the instance fields the cluster collectively
    touches. Emitted as a side-channel by ``_compute_lcom4`` and consumed
    by the Extract Class refactoring detector — when a class has
    ``lcom4 >= 2`` each group is a candidate extracted class. ``methods``
    and ``fields`` are stable-sorted (by first appearance / name) so the
    same class yields the same split across runs. ``calls`` are the members
    the cluster only calls (a base-class, abstract or trait-provided method):
    a use of the class, not state of its own.
    """

    methods: list[str]
    fields: list[str]
    calls: tuple[str, ...] = ()


@dataclass(frozen=True)
class MemberUse:
    """What one method of a class reaches: the instance fields it reads or
    writes and the sibling methods it calls. Constructors have none (they
    link no members in LCOM4). The Extract Class detector partitions a
    connected class by it."""

    name: str
    fields: frozenset[str]
    calls: frozenset[str]


@dataclass
class ClassComplexity:
    """Per-class aggregate metrics produced by the walker.

    Emitted only for languages whose ``LanguageNodeMap`` opts into
    class-level analysis (``class_kinds`` non-empty). Consumed by the
    ``low_cohesion`` (LCOM4) and ``god_class`` biomarkers.

    ``lcom4`` is the LCOM4 cohesion metric — the number of connected
    components in the graph whose nodes are the class's methods and whose
    edges link methods that share an instance field or call one another.
    ``1`` means a fully cohesive class (or "no signal": see the safety
    valve in ``_compute_lcom4``). Higher values mean the class splinters
    into unrelated method clusters.

    ``components`` carries those connected components as ``CohesionGroup``
    records (the method+field membership behind the ``lcom4`` integer).
    Empty when there is no cohesion signal (``lcom4`` was the ``1`` safety
    valve). Implicit-receiver languages keep only the components that count,
    so ``len(components) == lcom4``; explicit-receiver languages keep every
    component and ``lcom4`` counts those that touch a field (see
    ``_compute_lcom4``). The Extract Class refactoring detector reads it
    directly: it *is* the split.
    """

    name: str
    start_line: int  # 1-indexed
    end_line: int  # 1-indexed
    method_count: int
    total_nloc: int
    methods: list[FunctionComplexity]
    lcom4: int = 1
    max_method_ccn: int = 0
    field_count: int = 0
    components: list[CohesionGroup] = field(default_factory=list)
    # Tight Class Cohesion (Bieman-Kang): the fraction of method pairs that
    # share at least one instance field, in ``[0, 1]`` — higher is more
    # cohesive. ``1.0`` is the "no signal" default (fewer than two methods, or
    # a language whose member access we do not map), mirroring the ``lcom4``
    # safety valve. A cohesive Extract Class split raises the worst split
    # class's TCC toward ``1``; the enrich self-check reads it before/after.
    tcc: float = 1.0
    # Every method is fixed by a contract the class implements (a Rust
    # ``impl Trait for T``): none can move out, and cohesion is not scored.
    contract_impl: bool = False
    # Names of the methods that read or write an instance field of this class,
    # explicitly or by bare name. ``components`` drops single-field groups on
    # implicit-receiver languages, so a service method using its one injected
    # repository is only visible here; Move Method reads it.
    field_readers: frozenset[str] = frozenset()
    # The grammar node type of the declaration (``class``, ``module``, ...):
    # a Ruby ``module`` is never instantiated, so it is a mixin or a function
    # bag, not a class.
    kind: str = ""
    # The class extends another class (``LanguageNodeMap.extends_class``), so
    # its methods may use inherited members the cohesion graph cannot see.
    extends_class: bool = False
    # Declared inside another class: its methods may read the outer class's
    # members (a Java inner class), which the cohesion graph cannot see.
    nested: bool = False
    # Methods bound to this class: an override or overridable member
    # (``override``, ``virtual``, ``abstract``, ``open``, ``@Override``), a
    # ``synchronized`` one (it shares the instance monitor), or one a framework
    # finds by an annotation, attribute or decorator on it (a route, a
    # transaction boundary, a wired handler). Moving one breaks that binding.
    pinned_methods: frozenset[str] = frozenset()
    # Per-method member use, filled for a scored class of at least
    # ``MEMBER_USE_MIN_METHODS`` methods (smaller ones are never split by
    # responsibility), in method order. Constructors are left out.
    member_use: tuple[MemberUse, ...] = ()
    # Methods that use the class beyond its instance fields: they name a
    # static field it declares (a shared cache, a mapper, a logger) or pass
    # ``this`` / ``self`` itself on as a value.
    self_bound: frozenset[str] = frozenset()
    # Fields declared fixed after construction (``final``, ``readonly``,
    # Kotlin ``val`` without a getter): an injected dependency two classes can
    # both hold.
    fixed_fields: frozenset[str] = frozenset()
    # A C# ``partial`` type, measured from this part alone. Another part may
    # live in another file, which only the repository can tell, so the health
    # pass clears the cohesion fields when it does (``clear_split_partials``).
    partial: bool = False


@dataclass(frozen=True)
class ErrorHandlingHit:
    """One error-handling anti-pattern occurrence in a file.

    Collected by the walker's whole-tree pass (see
    ``complexity.error_handling._eh_visit``) and consumed by the ``error_handling``
    biomarker. ``kind`` is one of:

    - ``swallowed_catch`` — a catch/except whose body has no real handling
      (empty, or only ``pass`` / ``...`` / a docstring / comments).
    - ``bare_except`` — Python truly-catch-all ``except:`` / ``except
      BaseException:`` (also swallows KeyboardInterrupt / SystemExit),
      regardless of body.
    - ``broad_except`` — Python ``except Exception:`` (broad, but cannot catch
      the BaseException-only interrupts), regardless of body.
    - ``unsafe_unwrap`` — Rust ``.unwrap()`` / ``.expect()`` /
      ``.unwrap_unchecked()`` calls (latent panic-on-error). Suppressed inside
      ``#[test]`` / ``#[cfg(test)]`` items and where the call provably cannot
      panic (a guarded receiver, a ``write!`` into a ``String``).
    - ``panic_macro`` — Rust ``panic!`` / ``unreachable!`` / ``todo!`` /
      ``unimplemented!`` macros (unconditional abort). Suppressed inside tests.
    - ``go_swallow`` — Go empty ``if err != nil {}`` block, or a trailing
      blank-identifier discard of a multi-return call's value.
    """

    kind: str
    line: int  # 1-indexed
    # The idiom this hit is: a Rust invariant assertion (``lock_poison``,
    # ``thread_join``, ``invariant_expect``, ``unreachable``, see
    # ``complexity.rust_unwrap``) or a deliberate Python ``except Exception``
    # (``fallback``, ``explained``). ``None`` for a plain occurrence.
    idiom: str | None = None


@dataclass(frozen=True)
class PerfHit:
    """One performance-risk occurrence in a file (the ``performance`` dimension).

    Collected by the walker's whole-tree perf pass (see
    ``_collect_perf_hits``) and lifted into findings by the perf biomarkers.
    Precision-first: every hit is loop-body-scoped and execution-sink-gated so
    an unsupported language / parse failure / builder-only call yields nothing.

    ``kind`` is one of:

    - ``io_in_loop`` — an execution sink at an I/O boundary (db / network /
      filesystem / subprocess) inside a real, data-dependent loop body. The
      boundary kind is carried in ``detail``.
    - ``string_concat_in_loop`` — string accumulation (``+=`` onto a string)
      inside a loop, instead of a buffer / ``join``.
    - ``blocking_sync_in_async`` — a known blocking sync call (``time.sleep`` /
      sync ``requests`` / ``subprocess`` / ``os.system`` / bare ``open``) inside
      an ``async def``, not awaited. ``detail`` carries the offending API.
    - ``resource_construction_in_loop`` — a heavy I/O client / connection
      (``sqlite3.connect`` / ``httpx.Client`` / ``boto3.client`` / ``new
      PrismaClient``) constructed each iteration instead of hoisted.
    - ``lock_in_loop`` — a lock acquired each iteration (``lock.acquire`` /
      ``mu.Lock`` / ``synchronized`` / ``lock(x){}``); a contention signal that
      activates the ``lock`` I/O boundary kind.
    - ``serial_await_in_loop`` — an awaited I/O sink in a loop body (the
      missed-``gather`` / ``Promise.all`` shape). ``detail`` carries the
      boundary kind. Rides alongside ``io_in_loop`` as an advisory co-signal.
    - ``membership_test_against_list_in_loop`` — ``x in big_list`` (or
      ``big_list.includes(x)``) inside a loop where the right operand is a known
      list -> O(n·m); a set would make each probe O(1).

    Phase-7b markers (``func_start``-carrying so the centrality gate can resolve
    the enclosing function to a graph symbol node):

    - ``nested_loop_with_io`` — an I/O sink in the inner body of a nested loop
      (``loop_depth >= 2``) -> O(n·m) round-trips. Rides alongside ``io_in_loop``;
      the nesting itself raises confidence, so it is NOT centrality-gated.
    - ``nested_loop_quadratic`` — a data-dependent loop nested inside another
      (O(n^2) shape). Emitted as a *candidate*; the centrality gate keeps it
      ONLY in a hot/central function (the gate is the precision fix).
    - ``hot_path_sync_io`` — a blocking (non-awaited) I/O sink at ``loop_depth 0``.
      Emitted as a *candidate*; survives only in a top-centrality function.
    - ``blocking_io_under_lock`` — an I/O sink reached while a block-scoped lock
      (C# ``lock``/Java ``synchronized``) is held. Same-function (sink lexically
      under the lock) is emitted here; the cross-function case is added by
      ``perf.gated.collect_blocking_io_under_lock``.

    The Phase-7a markers above are emitted via the dialect ``loop_call_marker`` /
    ``loop_stmt_marker`` hooks (and the inline awaited-sink path for
    ``serial_await_in_loop``), so each is per-language opt-in.
    """

    kind: str
    line: int  # 1-indexed
    function: str | None = None
    detail: str = ""
    # 1-indexed ``def`` line of the enclosing function (0 = module scope). Lets
    # the centrality gate (Phase 7b) resolve a candidate hit to its graph symbol
    # node without a separate lookup. 0 for hits where it is irrelevant.
    func_start: int = 0
    # Reachability path for a cross-function hit: the resolved symbol-node
    # chain ``A -> B -> ... -> sink`` (PR4). Empty for same-function hits —
    # its emptiness is what distinguishes the two cases downstream.
    path: tuple[str, ...] = ()
    # How the first interprocedural hop was resolved. ``direct`` is the
    # same-function default; cross-function bridges set ``call-site`` or the
    # labelled legacy ``name-fallback``. Ranking can therefore use provenance
    # without re-reading or re-walking the graph.
    resolution_basis: str = "direct"
    # Set by the dataflow promotion pass (``perf.promotion``) when intra-
    # procedural reaching definitions PROVE the enclosing loop carries no data
    # dependence between iterations, turning an advisory "if the iterations are
    # independent" hedge into an asserted finding. Only ever flipped for the
    # advisory markers the promotion pass targets; left ``False`` everywhere the
    # proof is unavailable (no dialect, guard trip, non-convergence) or the loop
    # genuinely carries a dependence. The biomarker sharpens its message when set.
    promoted: bool = False
    # What the innermost enclosing loop proves (same-function hits only).
    loop: LoopFacts | None = None
    # 1-indexed header line of the innermost data-dependent loop the hit runs
    # in (for a cross-function hit, the loop around the call site); 0 when none.
    loop_line: int = 0
    # Distinct direct callers of the enclosing function, set only on the
    # centrality-gated ``hot_path_sync_io`` hit; 0 everywhere else.
    callers: int = 0
    # The per-iteration call as written at ``line`` (``session.get``), so a plan
    # can name what to batch; empty where the detector kept no call text.
    sink_call: str = ""
    # The variable the hit is about, as written: the string a ``+=`` grows
    # (``string_concat_in_loop``), the list a membership test probes
    # (``membership_test_against_list_in_loop``). One loop's hits on one
    # variable are one edit, and the plan names it. Empty for every other
    # kind and for a target that is not a plain name (``buf[0] += ...``).
    subject: str = ""

    def loop_facts(self) -> dict[str, Any]:
        """Loop facts, the call text and the subject for ``details``.

        Each key is absent when unset, so old findings are unchanged.
        """
        facts = self.loop.as_details() if self.loop is not None else {}
        if self.loop_line:
            facts["loop_line"] = self.loop_line
        if self.sink_call:
            facts["sink_call"] = self.sink_call
        if self.subject:
            facts["subject"] = self.subject
        return facts


@dataclass(frozen=True)
class PerfFnFacts:
    """Per-function facts the cross-function perf bridge needs (PR4).

    Collected on the same whole-tree perf pass as ``PerfHit``. Two signals:

    - ``loop_call_targets`` — the rightmost names of calls made inside a loop
      body that are NOT themselves a direct I/O sink (those are already a
      same-function ``io_in_loop`` hit). Each is a candidate helper whose body
      might reach a sink transitively — the entry points of the reachability
      walk.
    - ``bare_sink_kind`` — the boundary kind of an I/O sink this function
      executes at ``loop_depth 0`` (its own top level, not nested in a loop),
      else ``None``. A function with a bare sink is a *reachability target*:
      when a loop in another function calls into it, that sink runs once per
      iteration. The ``loop_depth 0`` requirement is deliberate — a sink the
      function runs inside its own loop is already counted there.

    ``func_start`` is the 1-indexed line of the enclosing function's ``def``
    (0 for module scope, which maps to the synthetic ``::__module__`` node);
    the bridge resolves it to a graph symbol node by line containment.

    ``lock_call_targets`` is the Phase-7b analogue of ``loop_call_targets``: the
    rightmost names of non-sink calls made while a block-scoped lock is held.
    Each is a candidate helper whose body might reach a sink transitively —
    the cross-function ``blocking_io_under_lock`` entry points.
    """

    function: str | None
    func_start: int
    # ``(callee_name, call_line)`` pairs for the loop-nested non-sink calls.
    loop_call_targets: tuple[tuple[str, int], ...]
    bare_sink_kind: str | None
    # ``(callee_name, call_line)`` pairs for non-sink calls under a held lock.
    lock_call_targets: tuple[tuple[str, int], ...] = ()
    # Phase-7b centrality-gated facts the engine turns into hits only for a hot
    # function. ``nested_loop_line`` is a representative data-dependent
    # nested-loop site (0 = none -> ``nested_loop_quadratic``);
    # ``blocking_sink_{kind,line}`` is the first non-awaited loop_depth-0 I/O
    # sink (None/0 = none -> ``hot_path_sync_io``).
    nested_loop_line: int = 0
    blocking_sink_kind: str | None = None
    blocking_sink_line: int = 0
    # ``(call_line, facts)`` for loop-nested calls whose loop settles a fact, so a
    # cross-function hit reports the trip count and chunking of the loop that pays it.
    loop_call_facts: tuple[tuple[int, LoopFacts], ...] = ()
    # ``(call_line, loop header line)`` for the same loop-nested calls.
    loop_call_lines: tuple[tuple[int, int], ...] = ()
    # ``(callee_name, call_line)`` of the calls made inside a closure bound to a
    # user event: calling this function does not make them.
    event_calls: tuple[tuple[str, int], ...] = ()
    # ``(callee_name, call_line)`` of the loop-nested calls that go to the loop's
    # element itself, a provider or a listener. Kept by name: another call on the
    # line may only be handed the element, and that one can be batched.
    other_receiver_calls: tuple[tuple[str, int], ...] = ()


@dataclass
class FileComplexity:
    """Walker output for one file: per-function and per-class metrics.

    ``walk_file`` returns this; ``walk_file_complexity`` is the
    backward-compatible thin wrapper that returns only ``functions``.
    """

    functions: list[FunctionComplexity]
    classes: list[ClassComplexity]
    file_nloc: int = 0
    # Error-handling anti-pattern occurrences (whole-tree pass). Empty when
    # the language is unsupported or parsing failed — "no signal", never a
    # false positive.
    error_handling_hits: list[ErrorHandlingHit] = field(default_factory=list)
    # Performance-risk occurrences (whole-tree perf pass). Empty when the
    # language opts out of the perf pass (no ``call_kinds``) or parsing failed.
    perf_hits: list[PerfHit] = field(default_factory=list)
    # ``perf.unbounded_reduction`` hits. Apart from ``perf_hits`` because the
    # cross-function and promotion passes run on those first.
    unbounded_reductions: list[PerfHit] = field(default_factory=list)
    # Names imported from an I/O-typed library in this file, mapped to their
    # boundary kind (db / network / filesystem / subprocess / lock). The
    # per-file import bridge; PR4's cross-function reachability consumes it.
    io_boundary_names: dict[str, str] = field(default_factory=dict)
    # Per-function facts feeding PR4's cross-function N+1 detection: which
    # callees each function invokes inside a loop body, and whether the
    # function holds a bare (non-loop) I/O sink. Empty when the language opts
    # out of the perf pass. Consumed by ``perf.crossfn``, not by a biomarker.
    perf_fn_facts: list[PerfFnFacts] = field(default_factory=list)
    # Test cases here whose call edges reach a function that asserts, keyed
    # by the test's 1-indexed start line. Filled by a graph pre-pass after the
    # walk (``asserts.oracle_reach``), never by the walker, so a cached walk
    # neither carries nor stores one. Read by ``assertion_free_test``.
    cross_file_oracles: dict[int, OracleReach] = field(default_factory=dict)
    # True when the file carries co-located tests that the filename/dir
    # heuristic cannot see — e.g. Rust ``#[cfg(test)] mod tests`` blocks,
    # which live inside the source file itself. OR'd into ``has_test_file``
    # so well-tested inline-test files aren't flagged as untested. Only ever
    # flips a file from "untested" to "tested", so it can silence a finding
    # but never invent one.
    has_inline_tests: bool = False
    # 1-indexed ``(start_line, end_line)`` spans of Rust test-only code: a
    # ``#[cfg(test)]``-gated ``mod``/``impl`` (whole span, including any
    # undecorated helper fns nested inside it) or a directly ``#[test]`` /
    # ``#[tokio::test]`` / ``#[rstest]``-marked ``fn``. Computed once from the
    # SAME parsed tree ``walk_file`` already builds — no extra parse. Rust-only
    # (empty for every other language); the Phase-7b centrality gate
    # (``perf.gated.collect_centrality_gated``) uses it to keep a
    # ``PerfFnFacts.func_start`` line from ever emitting a ``hot_path_sync_io``
    # / ``nested_loop_quadratic`` hit for inline test code the file-level
    # ``is_test`` heuristic can't see.
    rust_test_line_ranges: tuple[tuple[int, int], ...] = field(default_factory=tuple)
