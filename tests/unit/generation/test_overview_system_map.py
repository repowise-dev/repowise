"""The system map is part of the repository overview.

It is built from structure and has to survive every path the overview can be
produced by: the model path, the deterministic path, and the fallback taken
when the provider fails. Losing it on the fallback would mean a provider
outage silently costs the wiki its diagram. A model only renames what the
structure drew, through a JSON block that never reaches the page.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from urllib.parse import unquote

import pytest

from repowise.core.generation.architecture_map import (
    MapEdge,
    MapNode,
    SystemMap,
    _areas,
    _unit_node,
    build_system_map,
)
from repowise.core.generation.architecture_mermaid import system_map_data, system_map_section
from repowise.core.generation.context_assembler import ContextAssembler
from repowise.core.generation.models import GeneratedPage
from repowise.core.generation.page_generator import PageGenerator, PriorPage
from repowise.core.generation.page_generator.pertype import SYSTEM_MAP, SYSTEM_MAP_NAMES
from repowise.core.providers.llm.base import GeneratedResponse
from repowise.core.providers.llm.mock import MockProvider
from tests.unit._build_units import services_at


def _map() -> SystemMap:
    return build_system_map(
        {"cli/main.py": "python", "core/engine.py": "python", "core/store.py": "python"},
        [
            ("cli/main.py", "core/engine.py", "imports"),
            ("core/engine.py", "core/store.py", "calls"),
        ],
        repo_name="demo",
        services=services_at(["cli/pyproject.toml", "core/pyproject.toml"]),
        entry_points=["cli/main.py"],
    )


_NAMED_REPLY = (
    "# demo: overview\n\nDemo does things.\n\n## Using it\n\n1. Run it.\n\n"
    "## How the parts fit\n\nParts.\n\n"
    "```json\n"
    '{"caption": "Commands reach the engine.", '
    '"nodes": [{"id": "n_core", "label": "Processing engine", "role": "Does the work"}], '
    '"edges": [{"from": "n_cli", "to": "n_core", "verb": "drives"}]}\n'
    "```\n"
)


class _OutageProvider(MockProvider):
    """A provider that fails the way a real outage does: every call raises."""

    async def generate(self, *args, **kwargs):
        raise RuntimeError("upstream 529 overloaded")


@pytest.fixture
def model_gen(sample_config) -> PageGenerator:
    return PageGenerator(MockProvider(), ContextAssembler(sample_config), sample_config)


@pytest.fixture
def naming_gen(sample_config) -> PageGenerator:
    provider = MockProvider(responses=[GeneratedResponse(_NAMED_REPLY, 100, 50)])
    return PageGenerator(provider, ContextAssembler(sample_config), sample_config)


@pytest.fixture
def outage_gen(sample_config) -> PageGenerator:
    return PageGenerator(_OutageProvider(), ContextAssembler(sample_config), sample_config)


@pytest.fixture
def deterministic_gen(sample_config) -> PageGenerator:
    cfg = replace(sample_config, deterministic=True)
    return PageGenerator(MockProvider(), ContextAssembler(cfg), cfg)


async def _overview(
    gen: PageGenerator, sample_repo_structure, system_map: SystemMap | None
) -> GeneratedPage:
    return await gen.generate_repo_overview(
        sample_repo_structure,
        pagerank={},
        sccs=[],
        community={},
        repo_name="demo",
        system_map=system_map,
    )


async def test_model_written_overview_carries_the_map(model_gen, sample_repo_structure):
    page = await _overview(model_gen, sample_repo_structure, _map())
    assert "## System map" in page.content
    assert 'n_cli -->|"imports"| n_core' in page.content
    prompt = model_gen._provider.calls[-1]["user_prompt"]
    assert "### System map to name" in prompt and '"id": "n_core"' in prompt


async def test_model_names_reach_the_map_and_the_block_does_not(naming_gen, sample_repo_structure):
    page = await _overview(naming_gen, sample_repo_structure, _map())
    assert "<b>Processing engine</b>" in page.content
    assert 'n_cli -->|"drives"| n_core' in page.content
    assert "Commands reach the engine." in page.content
    assert "```json" not in page.content
    sections = [page.content.index(h) for h in ("## Using it", "## System map", "## How the")]
    assert sections == sorted(sections)


async def test_deterministic_overview_carries_the_map(deterministic_gen, sample_repo_structure):
    page = await _overview(deterministic_gen, sample_repo_structure, _map())
    assert "```mermaid" in page.content
    assert 'n_cli -->|"imports"| n_core' in page.content


async def test_provider_outage_keeps_the_map(outage_gen, sample_repo_structure):
    """A provider outage costs the prose around the diagram, never the diagram."""
    page = await _overview(outage_gen, sample_repo_structure, _map())
    assert "```mermaid" in page.content
    assert 'n_cli -->|"imports"| n_core' in page.content


async def test_one_map_per_page(model_gen, sample_repo_structure):
    page = await _overview(model_gen, sample_repo_structure, _map())
    assert page.content.count("```mermaid") == 1


async def test_no_map_available_leaves_the_page_alone(model_gen, sample_repo_structure):
    """No structure to draw must not stamp an empty diagram block onto the page."""
    page = await _overview(model_gen, sample_repo_structure, None)
    assert "```mermaid" not in page.content
    assert page.content.strip()


def _parse_drawn(content: str) -> dict:
    """The map read back out of the drawn section, the way a mermaid reader reads it."""
    section = content[content.index("## System map") :]
    head, body = section.split("```mermaid\n", 1)
    body = body.split("\n```", 1)[0]
    nodes, edges, pages, titles = [], [], {}, {}
    for line in (raw.strip() for raw in body.splitlines()):
        if sub := re.match(r'^subgraph tier_(\w+)\["(.*)"\]$', line):
            titles[sub.group(1)] = sub.group(2)
        elif node := re.match(
            r'^(n_\w+)\W+"<b>(.*?)</b>(?:<br/><small>(.*?)</small>)?"\W+:::(\w+)$', line
        ):
            nodes.append({"id": node[1], "tier": node[4], "name": node[2], "role": node[3]})
        elif edge := re.match(r'^(n_\w+) (-->|==>)\|"(.*)"\| (n_\w+)$', line):
            edges.append(
                {"source": edge[1], "target": edge[4], "verb": edge[3], "heavy": edge[2] == "==>"}
            )
        elif click := re.match(r'^click (n_\w+) "\?page=([^"]*)"', line):
            pages[click[1]] = unquote(click[2])
    for n in nodes:
        n["page_id"] = pages.get(n["id"])
    return {
        "caption": " ".join(head.split("\n", 1)[1].split()),
        "nodes": nodes,
        "edges": edges,
        "titles": titles,
    }


def _drawn_fields(data: dict) -> dict:
    nodes = [{k: v for k, v in n.items() if k != "path"} for n in data["nodes"]]
    return {"caption": data["caption"], "nodes": nodes, "edges": data["edges"]}


_EDGY_MAP = SystemMap(
    nodes=(
        MapNode(id="n_actor_user", tier="actor", name="Developer", role="runs commands"),
        MapNode(
            id="n_cli",
            tier="surface",
            name="Tools & Scripts: Development and Production Commands",
            role="12 Python files",
            path="cli",
            page_id="cli",
        ),
        MapNode(id="n_core", tier="engine", name="Engine", role="", path="", page_id="core"),
        MapNode(id="n_store", tier="store", name="PostgreSQL", role="data"),
    ),
    edges=(
        MapEdge("n_actor_user", "n_cli", "runs"),
        MapEdge("n_cli", "n_core", "drives | calls", heavy=True),
        MapEdge("n_core", "n_store", "reads and writes"),
    ),
    omitted=("tools", "docs"),
    arrows_cut=True,
)


def test_stored_data_reads_as_the_diagram_draws_it():
    """Identity with the drawn section: the same map whichever one a reader takes."""
    data = json.loads(json.dumps(system_map_data(_EDGY_MAP, "demo")))
    drawn = _parse_drawn(system_map_section(_EDGY_MAP, "demo"))
    assert _drawn_fields(data) == {k: drawn[k] for k in ("caption", "nodes", "edges")}
    assert "Not drawn here: tools, docs." in data["caption"]
    assert [e["heavy"] for e in data["edges"]] == [False, True, False]
    assert {n["id"]: n["path"] for n in data["nodes"]} == {
        "n_actor_user": None,
        "n_cli": "cli",
        "n_core": "",
        "n_store": None,
    }
    # The lone "Engine" box blanks its tier title in the diagram; the data keeps it.
    assert drawn["titles"]["engine"] == " "
    assert data["tier_titles"] == {
        "actor": "Who uses it",
        "surface": "Ways in",
        "engine": "Engine",
        "store": "Data store",
    }


@pytest.mark.parametrize("gen_name", ["naming_gen", "deterministic_gen", "outage_gen"])
async def test_every_overview_path_stores_the_map_it_drew(gen_name, request, sample_repo_structure):
    page = await _overview(request.getfixturevalue(gen_name), sample_repo_structure, _map())
    data = page.metadata[SYSTEM_MAP]
    drawn = _parse_drawn(page.content)
    assert _drawn_fields(data) == {k: drawn[k] for k in ("caption", "nodes", "edges")}


async def test_the_stored_map_carries_the_model_names(naming_gen, sample_repo_structure):
    page = await _overview(naming_gen, sample_repo_structure, _map())
    data = page.metadata[SYSTEM_MAP]
    assert {n["id"]: n["name"] for n in data["nodes"]}["n_core"] == "Processing engine"
    assert data["caption"] == "Commands reach the engine."


async def test_no_map_stores_no_data(model_gen, sample_repo_structure):
    page = await _overview(model_gen, sample_repo_structure, None)
    assert SYSTEM_MAP not in page.metadata


async def test_overview_prompt_includes_repository_source_evidence(
    model_gen, sample_repo_structure
):
    config = replace(
        model_gen._config,
        source_evidence_files={
            "repo_overview": ("README.md", "docs/ARCHITECTURE.md"),
        },
    )
    generator = PageGenerator(model_gen._provider, ContextAssembler(config), config)
    await generator.generate_repo_overview(
        sample_repo_structure,
        pagerank={},
        sccs=[],
        community={},
        repo_name="demo",
        source_map={
            "README.md": b"Demo turns source archives into indexed documentation.",
            "docs/ARCHITECTURE.md": b"The parser feeds a graph and then a wiki generator.",
        },
    )

    prompt = generator._provider.calls[-1]["user_prompt"]
    assert "## Additional repository evidence" in prompt
    assert '<repository-file path="README.md">' in prompt
    assert "turns source archives into indexed documentation" in prompt
    assert '<repository-file path="docs/ARCHITECTURE.md">' in prompt


async def test_a_reused_overview_keeps_its_names_and_recompiles_the_map(
    naming_gen, sample_config, sample_repo_structure
):
    """A cache hit makes no call, keeps the stored names, and draws today's structure."""
    first = await _overview(naming_gen, sample_repo_structure, _map())
    assert first.metadata[SYSTEM_MAP_NAMES]["nodes"][0]["label"] == "Processing engine"
    provider = MockProvider()
    prior = {
        first.page_id: PriorPage(
            source_hash=first.source_hash,
            model_name=provider.model_name,
            content=first.content.replace('n_cli -->|"drives"|', 'n_cli -->|"stale"|'),
            metadata=first.metadata,
        )
    }
    reused = PageGenerator(
        provider, ContextAssembler(sample_config), sample_config, prior_pages=prior
    )
    page = await _overview(reused, sample_repo_structure, _map())
    assert provider.call_count == 0
    assert 'n_cli -->|"drives"| n_core' in page.content
    assert "<b>Processing engine</b>" in page.content
    assert page.content.count("```mermaid") == 1


async def test_outage_reuses_the_stored_names(sample_config, sample_repo_structure):
    prior = {
        "repo_overview:demo": PriorPage(
            source_hash="other",
            model_name="mock",
            content="",
            metadata={SYSTEM_MAP_NAMES: {"nodes": [{"id": "n_cli", "label": "Command line"}]}},
        )
    }
    gen = PageGenerator(
        _OutageProvider(), ContextAssembler(sample_config), sample_config, prior_pages=prior
    )
    page = await _overview(gen, sample_repo_structure, _map())
    assert "<b>Command line</b>" in page.content


async def test_a_keyless_render_keeps_the_stored_names(sample_config, sample_repo_structure):
    names = {"nodes": [{"id": "n_cli", "label": "Command line"}]}
    prior = {
        "repo_overview:demo": PriorPage(
            source_hash="other", model_name="mock", content="", metadata={SYSTEM_MAP_NAMES: names}
        )
    }
    cfg = replace(sample_config, deterministic=True)
    gen = PageGenerator(MockProvider(), ContextAssembler(cfg), cfg, prior_pages=prior)
    page = await _overview(gen, sample_repo_structure, _map())
    assert page.metadata[SYSTEM_MAP_NAMES] == names


def test_a_fallback_page_must_cover_a_clear_majority():
    files = {
        "cli/main.py": "python",
        "core/engine.py": "python",
        "core/store.py": "python",
        "core/model.py": "python",
        "core/util.py": "python",
    }
    edges = [
        ("cli/main.py", "core/engine.py", "imports"),
        ("core/engine.py", "core/store.py", "imports"),
    ]

    def core_node(pages):
        sm = build_system_map(files, edges, repo_name="demo", pages=pages)
        return next(n for n in sm.nodes if n.path == "core")

    assert core_node([("other", {"core/engine.py"})]).page_id == ""
    assert core_node([("other", {"core/engine.py", "core/store.py"})]).page_id == ""
    assert (
        core_node([("other", {"core/engine.py", "core/store.py", "core/model.py"})]).page_id
        == "other"
    )


def test_only_generated_pages_get_a_click_line():
    from types import SimpleNamespace

    import networkx as nx

    from repowise.core.generation.page_generator.system_map import build_run_system_map

    graph = nx.DiGraph()
    graph.add_edge("cli/main.py", "core/engine.py", edge_type="imports")
    parsed = [
        SimpleNamespace(
            file_info=SimpleNamespace(path=path, language=language, is_test=False),
            symbols=[object()],
        )
        for path, language in [
            ("cli/main.py", "python"),
            ("core/engine.py", "python"),
            ("cli/pyproject.toml", "toml"),
            ("core/pyproject.toml", "toml"),
        ]
    ]
    groups = [
        SimpleNamespace(key="cli", context_paths=("cli/main.py",), file_paths=("cli/main.py",)),
        SimpleNamespace(key="core", context_paths=("core/engine.py",), file_paths=("core/engine.py",)),
    ]
    run = SimpleNamespace(
        parsed_files=parsed,
        graph_builder=SimpleNamespace(graph=lambda: graph, build_units=None),
        external_systems=[],
        repo_path=None,
        repo_name="demo",
        pagerank={},
        kg_ctx=SimpleNamespace(get_entry_points=lambda: ["cli/main.py"]),
        source_map={},
        sel_module_groups=groups,
        completed_page_summaries={"cli": "summary"},
        module_page_content={},
    )
    sm = build_run_system_map(run)
    body = system_map_section(sm, "demo")
    assert 'click n_cli "?page=module_page%3Acli"' in body
    assert 'click n_core "?page=module_page%3Acore"' not in body

    # A resumed run skips the pages it finished before it stopped: they still exist.
    run.completed_ids = {"module_page:core"}
    body = system_map_section(build_run_system_map(run), "demo")
    assert 'click n_core "?page=module_page%3Acore"' in body


def test_a_big_part_is_described_by_its_largest_directories_not_its_first():
    src = "app/src/main/java/acme"
    sizes = {"alpha/one": 1, "alpha/two": 1, "beta": 2, "security": 40, "theme/finders": 25}
    members = [f"{src}/{d}/F{n}.java" for d, size in sizes.items() for n in range(size)]
    members.append(f"{src}/App.java")
    assert _areas(members) == [
        f"{src}/security (40)",
        f"{src}/theme/finders (25)",
        f"{src}/beta (2)",
        f"{src} (1 directly in it)",
        f"{src}/alpha/one (1)",
        f"{src}/alpha/two (1)",
    ]


def test_a_directory_with_many_small_children_stays_whole_beside_others():
    members = [f"a/C{n}/x.py" for n in range(200)] + ["b/y.py", "b/z.py"]
    assert _areas(members) == ["a (200)", "b (2)"]
    # Alone it is opened: its own name would say nothing about the part.
    assert len(_areas(members[:200])) == 200


def test_a_part_in_one_directory_says_how_many_files_it_does_not_name():
    files = {f"lib/f{n:02}.py": "python" for n in range(11)}
    node = _unit_node("lib", "n_lib", "engine", "lib", list(files), files, (), ())
    assert node.facts[-1].endswith("f07.py and 3 more")
    assert not any(fact.startswith("largest directories") for fact in node.facts)
