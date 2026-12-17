"""Extract Class detector — the flagship refactoring (Phase 1).

When a class's LCOM4 cohesion components splinter into two or more groups
(methods that share no fields or calls), each component is a candidate
extracted class. The split is not heuristic: it *is* the LCOM4 connected
components the walker already computed (``ClassComplexity.components``), so
the suggestion is deterministic and matches the ``low_cohesion`` /
``god_class`` biomarkers exactly.

The detector confirms the god-class shape with two Lanza-Marinescu signals
carried as evidence (WMC = Σ method McCabe; method/field counts), prices the
fix by rescoring the file without the matching biomarker finding, and emits one
``RefactoringSuggestion`` per splittable class with the concrete group
breakdown.

Precision-first — Extract Class is about partitioning *shared state* into
cohesive classes, so the gate demands genuine state to partition:

- the class is one the cohesion biomarker already flags (``lcom4 >= 2``,
  ``method_count >= _MIN_METHODS``), so the list never exceeds what health
  surfaces;
- at least two groups that are a class of their own: state (``holds_state``,
  two or more fields) and behaviour (two or more methods), so the class
  splits into independent clusters, not "one core + loose helpers".
  Accessors, setters or a counter over one field are how a data class or
  builder exposes its state, and one method is a method, not a class;
- the class extends no other class: its methods may use inherited members
  the cohesion graph cannot see, so a group is not a class of its own;
- a minimum field density (fields per method) — this rejects stateless
  strategy / dialect classes (many independent predicate methods, almost no
  shared state) that LCOM4 over-fires on but that should never be "split";
- the class is not declared inside another class: an inner class's methods
  read the outer class's members, which the graph cannot see;
- no class in the repository extends it: a subclass may override a method
  that would move.

The largest group stays: it is the class's main job. Each other group moves to
a class of its own when it is worth a class and free to leave: three or more
methods and ``_MIN_MOVED_NLOC`` lines of them, a class of ``_MIN_CLASS_NLOC``
lines or more, no call to a member the class does not declare, and no method
bound to the class (``ClassComplexity.pinned_methods``: an override point, a
``synchronized`` method, a framework-annotated route or handler). Methods in
no group stay where they are.

A class the ``god_class`` biomarker flags but LCOM4 cannot split (a few
injected dependencies reach most of its methods) is partitioned by
responsibility instead (``responsibilities``), under the same gates: the plan
moves the groups that own their state, share only fixed dependencies and call
nothing that stays, and says which dependencies both classes hold and which
methods delegate.
"""

from __future__ import annotations

from typing import Any

from repowise.core.analysis.graph_view import is_extended
from repowise.core.ingestion.symbol_identity import make_symbol_id

from ..complexity.class_analysis import cohesion_applies, holds_state
from ..complexity.models import CohesionGroup
from ..effort import effort_bucket
from ..gain import removal_gain
from .models import RECOVERED_SHARE, RefactoringContext, RefactoringSuggestion
from .naming import split_words
from .registry import RefactoringDetector, register
from .responsibilities import separable_responsibilities

# The cohesion biomarkers this detector answers. A class is only suggested
# for splitting if one of these flagged it, so the suggestion list never
# exceeds (and stays consistent with) what health already surfaces.
_SOURCE_BIOMARKERS = ("low_cohesion", "god_class")

# Mirror ``LowCohesionDetector._MIN_METHODS`` so a class we suggest splitting
# is exactly one the cohesion biomarker would also flag — never noise below
# its threshold.
_MIN_METHODS = 5

# Minimum shared-state density (instance fields per method) for a class to be
# a real Extract Class target. Stateless strategy/dialect classes — lots of
# independent predicate methods, near-zero shared fields — sit well below this
# (dogfooded at <=0.29 on our own ``*PerfDialect`` classes) and are rejected;
# genuinely stateful god classes sit at ~0.5 to 1.0.
_MIN_FIELD_DENSITY = 0.4


# A moved group is a class of its own only with this much behaviour: fewer
# methods or lines is a handful of accessors, and a reviewer calls the new
# class churn. Ceiling: a size bar, not a judgement of the responsibility.
_MIN_MOVED_METHODS = 3
_MIN_MOVED_NLOC = 30
# Below this many lines a class is small enough to read whole, and splitting
# it adds a class and its wiring for little gain.
_MIN_CLASS_NLOC = 200

# Name words that say what a method does, not what it is about.
_VERB_WORDS = frozenset(
    ["get", "set", "is", "has", "add", "remove", "delete", "insert", "update", "create", "find", "load", "save", "async", "by", "id", "ids", "all", "to", "from", "of", "with", "for", "and", "or", "count", "new", "handle", "on", "do", "make", "build", "check", "validate", "prepare", "process", "init", "the", "a", "an", "extract", "resolve", "parse", "calc", "calculate", "apply", "assemble", "import", "export", "replace", "try", "map", "compute", "determine", "ensure", "read", "write", "send", "generate", "convert", "format", "render", "copy", "merge", "if", "not"]
)
# Name words of a field's role, not its subject (``_newsCommentRepository``).
_ROLE_WORDS = frozenset(
    ["repository", "repo", "service", "manager", "settings", "cache", "context", "provider", "factory", "helper", "client", "logger", "log", "dao", "store", "mapper", "options", "config"]
)
# Class-name endings a split part keeps (``NewsService`` -> ``CommentService``).
_ROLE_SUFFIXES = (
    "Service", "Manager", "Controller", "Repository", "Handler", "Factory", "Provider",
    "Processor", "Resource", "Helper",
)


def _is_extractable(group: CohesionGroup) -> bool:
    """A group that could stand as its own class: it holds state and has
    more than one method."""
    return holds_state(group) and len(group.methods) >= 2


@register
class ExtractClassDetector(RefactoringDetector):
    name = "extract_class"

    def detect(self, ctx: RefactoringContext) -> list[RefactoringSuggestion]:
        out: list[RefactoringSuggestion] = []
        if not cohesion_applies(ctx.file_path, ctx.language):
            return out
        findings_by_class = self._findings_by_class(ctx)

        declared = [getattr(c, "name", None) for c in ctx.classes]
        for cls in ctx.classes:
            if not _may_split(ctx, cls, declared):
                continue
            matched = findings_by_class.get(cls.name, ())
            if cls.lcom4 >= 2:
                plan = self._by_cohesion(ctx, cls, matched)
            elif any(marker == "god_class" for _f, marker in matched):
                plan = self._by_responsibility(ctx, cls, matched)
            else:
                plan = None
            if plan is not None:
                out.append(plan)

        # Stable order: biggest recovery first, then by class name so ties
        # (and the no-finding case) are still deterministic.
        out.sort(key=lambda s: (-s.impact_delta, s.target_symbol))
        return out

    def _by_cohesion(
        self, ctx: RefactoringContext, cls: Any, matched: Any
    ) -> RefactoringSuggestion | None:
        """The LCOM4 split of an incohesive class, or ``None``."""
        field_density = cls.field_count / max(cls.method_count, 1)
        if field_density < _MIN_FIELD_DENSITY:
            return None
        # The split must partition real state into ≥2 stateful clusters.
        substantive = [g for g in getattr(cls, "components", None) or [] if _is_extractable(g)]
        if len(substantive) < 2:
            return None
        kept = max(substantive, key=lambda g: (_group_nloc(cls, g), -substantive.index(g)))
        moved = [g for g in substantive if g is not kept and _can_leave(cls, g)]
        if not moved:
            return None
        share = _moved_share(cls, moved, keep_rest=True)
        impact_delta, recovered, source = _best_recovery(ctx.findings, matched, share)
        groups = [
            {"name": _part_name(cls.name, g), "methods": list(g.methods), "fields": list(g.fields)}
            for g in moved
        ]
        return RefactoringSuggestion(
            refactoring_type=self.name,
            file_path=ctx.file_path,
            target_symbol=cls.name,
            line_start=cls.start_line,
            line_end=cls.end_line,
            plan={"groups": groups, "stays": _staying(cls, moved)},
            evidence={
                "lcom4": cls.lcom4,
                "method_count": cls.method_count,
                "field_count": cls.field_count,
                "wmc": sum(getattr(m, "ccn", 0) for m in getattr(cls, "methods", [])),
                "tcc": round(float(getattr(cls, "tcc", 1.0)), 3),
                RECOVERED_SHARE: round(recovered, 3),
            },
            impact_delta=impact_delta,
            effort_bucket=effort_bucket(cls.total_nloc),
            blast_radius={"dependents_count": ctx.dependents_count},
            confidence=self._confidence(cls),
            source_biomarker=source or _SOURCE_BIOMARKERS[0],
        )

    def _by_responsibility(
        self, ctx: RefactoringContext, cls: Any, matched: Any
    ) -> RefactoringSuggestion | None:
        """The responsibility split of a connected god class, or ``None``."""
        modularity, found = separable_responsibilities(cls)
        # The LCOM4 path's bar: a class of its own holds two or more fields.
        found = [
            r for r in found if len(r.fields) >= 2 and _group_nloc(cls, r) >= _MIN_MOVED_NLOC
        ]
        if not found:
            return None
        groups = [
            {
                "name": _part_name(cls.name, r),
                "methods": r.methods,
                "fields": r.fields,
                "shared": r.shared,
                "callers": r.callers,
            }
            for r in found
        ]
        share = _moved_share(cls, found, keep_rest=True)
        impact_delta, recovered, source = _best_recovery(ctx.findings, matched, share)
        return RefactoringSuggestion(
            refactoring_type=self.name,
            file_path=ctx.file_path,
            target_symbol=cls.name,
            line_start=cls.start_line,
            line_end=cls.end_line,
            plan={"groups": groups, "stays": _staying(cls, found), "split": "responsibility"},
            evidence={
                "lcom4": cls.lcom4,
                "method_count": cls.method_count,
                "field_count": cls.field_count,
                "wmc": sum(getattr(m, "ccn", 0) for m in getattr(cls, "methods", [])),
                "modularity": round(modularity, 3),
                RECOVERED_SHARE: round(recovered, 3),
            },
            impact_delta=impact_delta,
            effort_bucket=effort_bucket(cls.total_nloc),
            blast_radius={"dependents_count": ctx.dependents_count},
            # Shared dependencies and delegating callers make it a design step.
            confidence="medium",
            source_biomarker=source or "god_class",
        )

    @staticmethod
    def _findings_by_class(ctx: RefactoringContext) -> dict[str, list[tuple[Any, str]]]:
        """Map class name -> [(finding, source biomarker)] from the file's
        cohesion findings. The biomarkers report ``function_name`` = the class
        name.
        """
        by_class: dict[str, list[tuple[Any, str]]] = {}
        for f in ctx.findings:
            if getattr(f, "biomarker_type", "") not in _SOURCE_BIOMARKERS:
                continue
            name = getattr(f, "function_name", None)
            if not name:
                # Fall back to the details payload both biomarkers carry.
                name = (getattr(f, "details", {}) or {}).get("class_name")
            if not name:
                continue
            by_class.setdefault(name, []).append((f, getattr(f, "biomarker_type", "")))
        return by_class

    @staticmethod
    def _confidence(cls: object) -> str:
        """High when the god-class shape is unambiguous (many groups / many
        methods); medium for a clean two-way split."""
        lcom4 = getattr(cls, "lcom4", 0)
        method_count = getattr(cls, "method_count", 0)
        if lcom4 >= 3 or method_count >= 15:
            return "high"
        return "medium"


def _best_recovery(
    findings: list[Any], matched: list[tuple[Any, str]], share: float
) -> tuple[float, float, str]:
    """``(gain, share recovered, marker)`` for the finding the split recovers
    most of: ``low_cohesion`` whole, ``god_class`` by the moved *share*."""
    options = []
    for f, marker in matched:
        part = share if marker == "god_class" else 1.0
        options.append((removal_gain(findings, [(f, part)]), part, marker))
    return max(options, default=(0.0, 1.0, ""))


def _moved_share(cls: object, groups: list, *, keep_rest: bool = False) -> float:
    """Share of the class the split moves out, for a ``god_class`` finding.

    ``low_cohesion`` is answered whole: the split is the full LCOM4 partition.
    ``god_class`` is about size, and the largest group stays behind as the
    class, so only what leaves it is credited: the larger of the moved NLOC
    and moved CCN shares, as Extract Method credits a span.
    """
    methods = list(getattr(cls, "methods", []) or [])

    def size(names: set[str]) -> tuple[int, int]:
        picked = [m for m in methods if getattr(m, "name", None) in names]
        return sum(m.nloc for m in picked), sum(m.ccn for m in picked)

    total_nloc, total_ccn = size({getattr(m, "name", None) for m in methods})
    if total_nloc <= 0 or total_ccn <= 0:
        return 1.0
    if keep_rest:
        # Every group leaves; what is in none stays as the class.
        moved_nloc, moved_ccn = size({n for g in groups for n in getattr(g, "methods", [])})
        return max(moved_nloc / total_nloc, moved_ccn / total_ccn)
    kept_nloc, kept_ccn = max(size(set(getattr(g, "methods", []))) for g in groups)
    return max(1 - kept_nloc / total_nloc, 1 - kept_ccn / total_ccn)


def _may_split(ctx: RefactoringContext, cls: Any, declared: list[str | None]) -> bool:
    """Whether *cls* is a class whose groups could stand alone at all."""
    # A type declared in more than one block (Rust ``impl`` blocks, a Swift
    # extension) has methods outside this one that use its fields.
    if declared.count(cls.name) > 1:
        return False
    # Big enough to matter: a smaller class reads whole.
    if cls.method_count < _MIN_METHODS or cls.total_nloc < _MIN_CLASS_NLOC:
        return False
    # Its groups may lean on inherited members (a controller's ``ModelState``,
    # a web component's ``this.template``) or, inside another class, the outer
    # class's members; the graph sees neither.
    if getattr(cls, "extends_class", False) or getattr(cls, "nested", False):
        return False
    # A subclass may override what would move (Java methods are virtual
    # unless ``final``), so the split could change what runs.
    graph = ctx.graph
    return graph is None or not is_extended(graph, make_symbol_id(ctx.file_path, cls.name))


def _staying(cls: object, moved: list) -> list[str]:
    """The methods that stay in the class, constructors aside, in source order."""
    gone = {m for g in moved for m in g.methods}
    return list(
        dict.fromkeys(
            m.name
            for m in sorted(getattr(cls, "methods", []) or [], key=lambda m: m.start_line)
            if m.name not in gone and not getattr(m, "is_constructor", False)
        )
    )


def _group_nloc(cls: object, group: Any) -> int:
    names = set(group.methods)
    return sum(m.nloc for m in getattr(cls, "methods", []) or [] if m.name in names)


def _can_leave(cls: object, group: CohesionGroup) -> bool:
    """Whether a group is worth a class and free to leave *cls*: big enough,
    calling nothing the class does not declare, and holding no method bound
    to the class."""
    if len(group.methods) < _MIN_MOVED_METHODS or _group_nloc(cls, group) < _MIN_MOVED_NLOC:
        return False
    if group.calls:
        return False
    return not set(group.methods) & _held(cls)


def _held(cls: object) -> set[str]:
    """Methods that cannot leave the class: bound to it (``pinned_methods``)
    or using it beyond its instance fields (``self_bound``)."""
    return set(getattr(cls, "pinned_methods", ()) or ()) | set(getattr(cls, "self_bound", ()) or ())


def _subject_words(name: str) -> list[str]:
    """The words of a member name that say what it is about, singular."""
    out = []
    for word in dict.fromkeys(split_words(name)):
        word = word[:-1] if word.endswith("s") and len(word) > 3 else word
        if len(word) >= 3 and not word.isdigit() and word not in _VERB_WORDS | _ROLE_WORDS:
            out.append(word)
    return out


def _part_name(host: str, group: Any) -> str | None:
    """A starting name for the class a group moves to: the subject word its
    method and field names repeat most, with the host's role ending
    (``NewsService`` comment methods -> ``CommentService``). ``None`` when no
    word repeats."""
    counts: dict[str, int] = {}
    host_words = set(split_words(host))
    for name in [*group.methods, *getattr(group, "fields", ())]:
        for word in _subject_words(name):
            counts[word] = counts.get(word, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0] in host_words, kv[0]))
    if not ranked or ranked[0][1] < 2:
        return None
    suffix = next((r for r in _ROLE_SUFFIXES if host.endswith(r)), "")
    word = ranked[0][0].capitalize()
    return word + suffix if word.lower() + suffix.lower() != host.lower() else None
