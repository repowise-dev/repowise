"""What ``assemble_repo_overview`` hands the overview templates from the graph."""

from __future__ import annotations

from dataclasses import replace

from structlog.testing import capture_logs

from repowise.core.analysis.communities import CommunityInfo
from repowise.core.generation.context_assembler import ContextAssembler


def test_overview_context_carries_communities(sample_config, sample_repo_structure):
    """``community_info()`` is a dict keyed by community id, not a list."""

    class _Builder:
        def community_info(self):
            return {
                3: CommunityInfo(
                    community_id=3,
                    label="cli",
                    members=["a.py"],
                    size=1,
                    cohesion=0.5,
                    dominant_language="python",
                ),
                7: CommunityInfo(
                    community_id=7,
                    label="core",
                    members=["b.py", "c.py"],
                    size=2,
                    cohesion=0.12345,
                    dominant_language="python",
                ),
            }

    assembler = ContextAssembler(sample_config)
    ctx = assembler.assemble_repo_overview(
        sample_repo_structure, {}, [], {}, graph_builder=_Builder()
    )

    assert ctx.communities == [
        {"id": 7, "label": "core", "size": 2, "cohesion": 0.12},
        {"id": 3, "label": "cli", "size": 1, "cohesion": 0.5},
    ]


def test_barrels_rank_below_real_entry_points(sample_config, sample_repo_structure):
    """``is_entry_point`` is a filename heuristic whose generic stem set
    includes ``index``, so a buried re-export barrel arrived indistinguishable
    from a front door and could lead the list.

    The ranking demotes rather than drops, and that is still its contract: it
    orders what it is handed and holds no candidacy rule. Ingestion now drops
    deep glue leaves before the flag is set, so the buried paths below no
    longer arrive from a current index — this pins the ordering against a
    list built by hand, and against rows written by an older index that still
    carries them.
    """
    # ``sample_repo_structure`` is module-scoped, so mutating it in place leaks
    # into every later test in this file.
    structure = replace(
        sample_repo_structure,
        entry_points=[
            "src/features/checkout/api/index.ts",  # buried re-export leaf
            "packages/cli/src/index.ts",  # buried, but a real package entry
            "src/main.py",  # conventional name, shallow
        ],
    )

    assembler = ContextAssembler(sample_config)
    ctx = assembler.assemble_repo_overview(structure, {}, [], {})

    # Conventional name first; nothing lost.
    assert ctx.entry_points[0] == "src/main.py"
    assert set(ctx.entry_points) == set(structure.entry_points)


def test_overview_context_warns_when_communities_cannot_be_read(
    sample_config, sample_repo_structure
):
    """A builder that raises must say so, or the section is empty without a word."""

    class _Broken:
        def community_info(self):
            raise RuntimeError("graph not built")

    with capture_logs() as logs:
        ctx = ContextAssembler(sample_config).assemble_repo_overview(
            sample_repo_structure, {}, [], {}, graph_builder=_Broken()
        )

    assert ctx.communities == []
    warned = [e for e in logs if e["event"] == "overview_communities_unavailable"]
    assert len(warned) == 1
    assert warned[0]["error_type"] == "RuntimeError"
    assert warned[0]["log_level"] == "warning"


def test_overview_context_no_builder_is_silent(sample_config, sample_repo_structure):
    """No builder is not a failure, so it must not warn."""
    assembler = ContextAssembler(sample_config)
    with capture_logs() as logs:
        ctx = assembler.assemble_repo_overview(sample_repo_structure, {}, [], {})
    assert ctx.communities == []
    assert [e for e in logs if e["event"].startswith("overview_")] == []
