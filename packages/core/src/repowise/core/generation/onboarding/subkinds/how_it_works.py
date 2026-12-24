"""Onboarding subkind: How It Works.

The page that turns the static architecture into a movie — one end-to-end
trace through the system. The content adapts to repo archetype:

- service / app   → "when a request hits /api/X, here's what happens"
- library         → "when a consumer calls the public API, here's what runs"
- CLI tool        → "when you run `tool build`, here's what happens"
- pipeline        → "input becomes output, phase by phase"
- module          → generic fallback for utility collections

The operations are the ones the walkthrough pages follow (:mod:`...flow_pages`):
a model tells the page from those pages, and without one it names each
operation, where it starts and what it calls first.

Gate: at least one such operation *or* a detectable
non-trivial archetype. Skip flat utility-collection repos with no clear
flow.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from repowise.core.entries.model import API, CLI, ROUTE
from repowise.core.ingestion.languages.registry import REGISTRY

from ....support_paths import is_example_project_path
from ...entry_points import orientation_entry_points
from ...flow_titles import doc_line, in_markdown
from ...flow_trace import reached_by_calls
from ..docs import DocSection, doc_sections, rank_by_overlap, terms
from ..registry import SubkindSpec, register
from ..signals import OnboardingSignals, file_layer_map
from ..slots import SLOT_HOW_IT_WORKS, SLOT_TITLES, WALKTHROUGHS_KEY
from ..starts import STARTS_KEY, StartGroup, linked, starts_section, stored_starts, with_starts
from ..surface import Journey, Surfaces

if TYPE_CHECKING:
    from ...flow_pages import FlowPlan

#: Page metadata: what :func:`walkthrough_digest` read when the page was made.
WALKTHROUGH_DIGEST_KEY = "walkthrough_digest"

Archetype = Literal["service", "application", "cli", "library", "pipeline", "module"]

_TOP_FLOWS = 3
_TRACE_DISPLAY_HOPS = 8
# First calls named per operation; the walkthrough lists them all.
_SHOWN_CALLS = 5

# Framework hints by ecosystem, lower case: anything matching tilts the archetype.
_SERVICE_FRAMEWORK_HINTS: frozenset[str] = frozenset(
    {
        "fastapi",
        "flask",
        "starlette",
        "django",
        "uvicorn",
        "gunicorn",
        "express",
        "koa",
        "hapi",
        "nestjs",
        "microsoft.aspnetcore",
        "microsoft.aspnetcore.app",
        "actix-web",
        "axum",
        "rocket",
        "gin",
        "echo",
        "fiber",
        "spring-boot",
        "spring-webmvc",
    }
)
#: Last word of a command that starts a server.
_SERVER_COMMANDS = frozenset({"serve", "server", "runserver"})
_CLI_FRAMEWORK_HINTS: frozenset[str] = frozenset(
    {
        "click",
        "typer",
        "argparse",
        "fire",
        "commander",
        "yargs",
        "oclif",
        "cobra",
        "urfave/cli",
        "clap",
        "structopt",
    }
)
_PIPELINE_HINTS: frozenset[str] = frozenset(
    {
        "celery",
        "airflow",
        "prefect",
        "dagster",
        "apache-beam",
        "kafka",
        "rabbitmq",
    }
)


@dataclass
class FlowTrace:
    entry_point: str
    hops: list[str] = field(default_factory=list)
    score: float = 0.0
    lifecycle_breadth: int = 0


@dataclass
class Walkthrough:
    """One operation as the page without a model tells it."""

    page_id: str
    title: str
    does: str
    start: str
    path: str
    calls: list[str]

    @property
    def name(self) -> str:
        """The title for the page's Markdown."""
        return in_markdown(self.title)


@dataclass
class HowItWorksContext:
    repo_name: str
    archetype: Archetype
    archetype_evidence: list[str] = field(default_factory=list)
    flows: list[FlowTrace] = field(default_factory=list)
    entry_points: list[str] = field(default_factory=list)
    kg_tour_steps: list[dict] = field(default_factory=list)
    #: The main operations, each with its own page.
    walkthroughs: list[Walkthrough] = field(default_factory=list)
    #: The walkthrough pages a model wrote for them. When present the page is
    #: told from these, and the traced flows above are not used.
    journeys: list[Journey] = field(default_factory=list)
    #: Documentation sections ranked by what they share with the journeys.
    arch_docs: list[DocSection] = field(default_factory=list)
    #: Top-level parts, each with its own page's description.
    parts: list[Any] = field(default_factory=list)
    #: What starts the code, by kind.
    starts: list[StartGroup] = field(default_factory=list)
    #: Prose range under the default style, sized to the number of journeys.
    word_budget: tuple[int, int] | None = None

    def subject(self) -> str:
        """What a model tells the page from: it is written again when this changes.

        Not the diagrams, which are repaired after a page is written: the stored
        text would differ from the one this run read.
        """
        return "".join(f"{j.title}|{j.opening}|{_DIAGRAM.sub('', j.stages)}" for j in self.journeys)

    def page_metadata(self) -> dict[str, Any]:
        return {
            WALKTHROUGHS_KEY: [w.page_id for w in self.walkthroughs],
            WALKTHROUGH_DIGEST_KEY: walkthrough_digest(self.walkthroughs, self.starts),
            STARTS_KEY: stored_starts(self.starts),
        }

    def finish(self, content: str) -> str:
        """Add what a model is not asked to write."""
        return with_starts(content, starts_section(self.starts, self.repo_name))


def _serves(signals: OnboardingSignals) -> str:
    """What the code says of the HTTP operations it declares, ``""`` for none.

    A schema file (OpenAPI, proto, GraphQL) does not count: it describes an API
    this repository may as well call as serve. Neither does a test or an example.
    """
    code = REGISTRY.code_languages()
    n = sum(
        1
        for pf in signals.parsed_files
        if pf.file_info.is_api_contract
        and pf.file_info.language in code
        and signals.ships(pf.file_info.path)
    )
    return f"answers HTTP requests, in {n} file{'' if n == 1 else 's'}" if n else ""


def _classify_archetype(signals: OnboardingSignals) -> tuple[Archetype, list[str]]:
    """Return the most-likely archetype plus the evidence backing it.

    Heuristic, not authoritative — the LLM is told to treat this as a hint.
    """
    evidence: list[str] = []
    dep_names = {str(s.get("name", "")).lower() for s in signals.external_systems}

    service_hits = dep_names & _SERVICE_FRAMEWORK_HINTS
    cli_hits = dep_names & _CLI_FRAMEWORK_HINTS
    pipeline_hits = dep_names & _PIPELINE_HINTS

    serves = _serves(signals)
    # Read from the code, so it holds where no dependency manifest was inventoried.
    # A sample main under examples/ demonstrates the system rather than being it.
    app_mains = [
        p
        for p in getattr(signals.repo_structure, "application_mains", None) or []
        if not is_example_project_path(p)
    ]

    command = next((p.public for p in signals.flow_plans[:1] if p.kind == CLI), "")
    route = next((p.public for p in signals.flow_plans if p.kind == ROUTE), "")
    verb = command.rpartition(" ")[2]
    # `start` alone may start anything, a timer for one.
    starts_server = verb in _SERVER_COMMANDS or (
        verb == "start" and bool(service_hits or serves or route)
    )
    main_operation = f"its main operation is the command `{command}`"

    api = (signals.surfaces or Surfaces()).api
    # Its main operation is a call other code makes: a library, server parts or not.
    called = bool(api) and any(p.kind == API for p in signals.flow_plans[:1])
    if not called and (service_hits or serves or app_mains):
        web = bool(service_hits or serves)
        # A server beside a program whose main operation is a command comes second.
        if command and not starts_server and not (web and app_mains):
            evidence.append(main_operation)
            if serves:
                evidence.append(f"also {serves}")
            return "cli", evidence
        if app_mains:
            more = f" and {len(app_mains) - 1} more" if len(app_mains) > 1 else ""
            evidence.append(f"application main: `{app_mains[0]}`{more}")
        if service_hits:
            evidence.append(f"service framework(s) detected: {', '.join(sorted(service_hits))}")
        if serves:
            evidence.append(serves)
        elif route:
            evidence.append(f"answers HTTP requests, such as `{route}`")
        # A main alone says the code runs, not that anything calls it: a mobile
        # app or a desktop program has one too.
        return "service" if web or route or starts_server else "application", evidence

    # A top-level package whose re-exported names the user documentation
    # calls is a library first, even when it also ships a command.
    if api:
        evidence.append(f"documented public names: {', '.join(a.name for a in api[:3])}")
        return "library", evidence

    if command:
        evidence.append(main_operation)
        return "service" if starts_server else "cli", evidence

    if route:
        evidence.append(f"answers HTTP requests, such as `{route}`")
        return "service", evidence

    if cli_hits:
        evidence.append(f"CLI framework(s) detected: {', '.join(sorted(cli_hits))}")
        return "cli", evidence

    if pipeline_hits:
        evidence.append(f"pipeline framework(s) detected: {', '.join(sorted(pipeline_hits))}")
        return "pipeline", evidence

    # Entry-point shape: `__main__.py` or `bin/` is CLI-shaped, and so is a
    # repository that installs a program a user types.
    entry_points = list(getattr(signals.repo_structure, "entry_points", []))
    programs = (signals.surfaces or Surfaces()).programs
    if programs or any(
        ep.endswith("__main__.py") or "/bin/" in ep or ep.startswith("bin/") for ep in entry_points
    ):
        evidence.append(
            f"installs {', '.join(programs[:3])}"
            if programs
            else "entry point shape suggests a CLI (__main__ or bin/)"
        )
        return "cli", evidence

    # Packages with no entry point of their own are a library. Packages with
    # entry points are an application with several ways in: calling that a
    # library sent the page to narrate a configuration helper.
    packages = getattr(signals.repo_structure, "packages", []) or []
    if packages and not entry_points:
        evidence.append(f"{len(packages)} package(s) and no entry point of their own")
        return "library", evidence

    evidence.append("no service / CLI / library signal — treating as module collection")
    return "module", evidence


# Calls beside the main path: an early return, an error handler, a deferred call.
_BESIDE = ("early_exit", "handler", "cleanup")


def _first_calls(plan: FlowPlan) -> list[str]:
    """The heaviest calls of the entry's main path, in the order the code makes them."""
    calls = [
        s
        for s in plan.steps
        if s.parent == 0 and s.relation == "calls" and s.context not in _BESIDE
    ]
    heaviest = dict.fromkeys(s.name for s in sorted(calls, key=lambda s: s.rank))
    shown = set(list(heaviest)[:_SHOWN_CALLS])
    return list(dict.fromkeys(s.name for s in calls if s.name in shown))


def walkthroughs(plans: Sequence[FlowPlan], graph: Any) -> list[Walkthrough]:
    """What the page says about each operation, from its traced steps."""
    out: list[Walkthrough] = []
    for plan in plans:
        head = plan.steps[0]
        does = doc_line(graph.nodes.get(head.symbol_id) or {})
        out.append(
            Walkthrough(
                page_id=plan.page_id,
                title=plan.title,
                # A title made from the sentence says it already.
                does="" if does and plan.title.startswith(does) else does,
                start=head.name,
                path=head.path,
                calls=_first_calls(plan),
            )
        )
    return out


def walkthrough_digest(rows: Sequence[Walkthrough], starts: Sequence[StartGroup] = ()) -> str:
    """Changes when what the page says about any operation, or what starts the code, changes."""
    return hashlib.sha256(repr((list(rows), list(starts))).encode()).hexdigest()[:16]


def _called(plan: FlowPlan) -> list[str]:
    """The steps the entry reaches by calls alone, which is how the prompt reads them."""
    return [plan.steps[at].symbol_id for at in sorted(reached_by_calls(plan.steps))]


def _flows(plans: Sequence[FlowPlan], layers: dict[str, str]) -> list[FlowTrace]:
    """The same operations as symbol ids, for the prompt written without walkthroughs."""
    return [
        FlowTrace(
            entry_point=plan.entry_id,
            hops=_called(plan)[:_TRACE_DISPLAY_HOPS],
            score=plan.score,
            lifecycle_breadth=len(
                {
                    layers.get(p) or (p.split("/", 1)[0] if "/" in p else "<root>")
                    for p in plan.files
                }
            ),
        )
        for plan in plans[:_TOP_FLOWS]
    ]


def _normalize_tour_step(step: dict) -> dict:
    """One template-facing shape for both tour-step generations.

    Legacy steps carry ``nodeIds`` + ``description``; curated steps carry a
    single ``target_path`` + evidence in ``reason``. The strict template
    (``step.nodeIds`` / ``step.description``) must never see a missing key.
    """
    node_ids = list(step.get("nodeIds") or [])
    if step.get("target_path"):
        node_ids.append(f"file:{step['target_path']}")
    return {
        "order": step.get("order", 0),
        "title": step.get("title", ""),
        "description": step.get("description") or step.get("reason") or "",
        "nodeIds": node_ids,
    }


#: A diagram as :mod:`...mermaid_safety` finds it, or the start of one the text was cut in.
_DIAGRAM = re.compile(r"```+[ \t]*mermaid.*?(?:```|\Z)", re.S)
#: Identifiers in backticks: the function and command names a walkthrough uses.
_CODE_SPAN = re.compile(r"`([^`\n]+)`")
_ARCH_WORDS = ("architecture", "design", "internals", "lifecycle", "overview", "how it works")


def _journey_docs(signals: OnboardingSignals, journeys: list[Journey]) -> list[DocSection]:
    """Documentation sections that talk about these journeys, best first.

    A section qualifies only by naming one of the walkthroughs' own
    identifiers, so documentation about some other feature stays out.
    """
    query = " ".join(f"{j.title} {j.opening} {j.stages}" for j in journeys)
    strong = {
        t for code in _CODE_SPAN.findall(query) for t in terms(code.replace(".", " ")) if len(t) >= 5
    }
    return rank_by_overlap(
        doc_sections(signals.doc_sources), query, strong=strong, boost_words=_ARCH_WORDS
    )


def _from_journeys(
    signals: OnboardingSignals,
    archetype: Archetype,
    evidence: list[str],
    rows: list[Walkthrough],
    starts: list[StartGroup],
) -> HowItWorksContext:
    """The page told from the walkthroughs written for the main operations."""
    journeys = list(signals.journeys)
    n = len(journeys)
    return HowItWorksContext(
        repo_name=signals.repo_name,
        archetype=archetype,
        archetype_evidence=evidence,
        walkthroughs=rows,
        journeys=journeys,
        arch_docs=_journey_docs(signals, journeys),
        parts=list(signals.parts),
        starts=starts,
        # About 80 words a journey plus the fixed sections: a flat range made
        # the model pad each journey paragraph to fill it.
        word_budget=(150 + 110 * n, 300 + 120 * n),
    )


def _build(signals: OnboardingSignals) -> HowItWorksContext | None:
    archetype, evidence = _classify_archetype(signals)
    rows = walkthroughs(signals.flow_plans, signals.graph_builder.graph())
    starts = linked(signals.starts, signals.flow_plans)
    if signals.journeys:
        return _from_journeys(signals, archetype, evidence, rows, starts)

    kg_tour = [_normalize_tour_step(s) for s in signals.kg_tour_steps or ()]

    # Gate: need either an operation to follow, tour steps, or a non-trivial archetype.
    if not rows and not kg_tour and archetype == "module":
        return None

    return HowItWorksContext(
        repo_name=signals.repo_name,
        archetype=archetype,
        archetype_evidence=evidence,
        flows=_flows(signals.flow_plans, file_layer_map(signals)),
        walkthroughs=rows,
        entry_points=orientation_entry_points(signals.repo_structure, limit=5),
        kg_tour_steps=kg_tour[:8],
        starts=starts,
    )


def _evidence_references(ctx: object) -> tuple[str, ...]:
    """Return distinct symbols shown in detected execution flows."""
    if not isinstance(ctx, HowItWorksContext):
        return ()
    references: list[str] = []
    for flow in ctx.flows:
        if flow.entry_point:
            references.append(flow.entry_point)
        references.extend(hop for hop in flow.hops if hop)
    return tuple(dict.fromkeys(references))


register(
    SubkindSpec(
        slot=SLOT_HOW_IT_WORKS,
        title=SLOT_TITLES[SLOT_HOW_IT_WORKS],
        template="how_it_works.j2",
        build_context=_build,
        evidence_references=_evidence_references,
        needs_parts=True,
    )
)
