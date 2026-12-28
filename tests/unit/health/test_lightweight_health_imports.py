"""The portable health read models stay cheap to import.

``analysis/health/__init__`` used to bind the analyzer engine eagerly, so an
import of the record adapters or of any pure fold under this package dragged in
ingestion, git blame and, through them, persistence — which is why the crud
layer had to defer its own imports back out of ``analysis.health`` to keep the
cycle from closing.

The engine now binds on first attribute access, and ``scoring`` keeps its one
biomarker import behind a ``TYPE_CHECKING`` gate. A consumer that only wants the
ranking, the folds or the trend arithmetic pays for none of it: the modules
below each reach about ten repowise modules, against the 419 and a
full set of tree-sitter grammars before. This is a guard, not a benchmark: it
fails when someone reintroduces an eager import, and says nothing about speed.
"""

from __future__ import annotations

import pickle
import subprocess
import sys
import textwrap

import pytest

_LIGHTWEIGHT = (
    "repowise.core.analysis.health.rows",
    "repowise.core.analysis.health.refactoring_summary",
    "repowise.core.analysis.health.ranking",
    "repowise.core.analysis.health.aggregation",
    "repowise.core.analysis.health.trends",
    "repowise.core.analysis.knowledge_map",
    "repowise.core.analysis.health.grading",
    "repowise.core.analysis.health.suggestions",
    "repowise.core.analysis.health.defect_accuracy",
    "repowise.core.analysis.module_health",
    "repowise.core.analysis.held_origins",
    "repowise.core.analysis.owners",
    "repowise.core.analysis.reviewers",
)

# Loading any of these means the seam stopped being portable: a downstream
# consumer holding plain records would be made to install a web framework, a
# database driver, a parser toolchain, or the whole analyzer to read a number.
#
# ``tree_sitter`` and the ingestion package are on the list because they are the
# heaviest tail and the easiest to reintroduce by accident: one runtime import
# of a biomarker type for an annotation pulls in every grammar. That is exactly
# what a `TYPE_CHECKING` gate in ``scoring`` currently prevents, and removing it
# has to fail here rather than in a downstream consumer's install.
_FORBIDDEN = ("fastapi", "sqlalchemy", "pydantic", "tree_sitter")
_FORBIDDEN_REPOWISE = (
    "repowise.core.persistence",
    "repowise.core.ingestion",
    "repowise.core.analysis.health.biomarkers",
    "repowise.core.analysis.health.engine",
    "repowise.server",
)


def _loaded_after_importing(module: str) -> set[str]:
    """Module names present in a fresh interpreter after importing *module*."""
    script = textwrap.dedent(
        f"""
        import importlib, sys
        importlib.import_module({module!r})
        print("\\n".join(sorted(sys.modules)))
        """
    )
    done = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return set(done.stdout.split())


@pytest.mark.parametrize("module", _LIGHTWEIGHT)
def test_the_read_models_import_without_the_heavy_layers(module: str) -> None:
    loaded = _loaded_after_importing(module)
    offenders = sorted(
        name
        for name in loaded
        if name in _FORBIDDEN or name.startswith(_FORBIDDEN_REPOWISE)
    )
    assert offenders == [], f"{module} pulled in {offenders}"


def test_the_engine_is_still_reachable_from_the_package() -> None:
    """Deferring the import must not remove the export."""
    from repowise.core.analysis.health import HEALTH_ANALYZER_VERSION, HealthAnalyzer, engine

    assert HealthAnalyzer.__name__ == "HealthAnalyzer"
    assert isinstance(HEALTH_ANALYZER_VERSION, int)
    assert engine.HEALTH_ANALYZER_VERSION is HEALTH_ANALYZER_VERSION


def test_an_unknown_package_attribute_still_raises_attribute_error() -> None:
    import repowise.core.analysis.health as health

    with pytest.raises(AttributeError):
        _ = health.NotAThing


_PY = "def outer(a):\n" + "".join(f"    if a > {n}:\n        a += {n}\n" for n in range(40)) + "    return a\n"


def _worker_jobs() -> list[tuple]:
    from repowise.core.analysis.health.complexity import walk_file

    # What the engine submits: a wrapper of its own would load it in every worker.
    from repowise.core.analysis.health.engine import (
        WalkJob,
        run_extract_method_job,
        run_walk_job,
    )
    from repowise.core.analysis.health.models import HealthFindingData, Severity
    from repowise.core.analysis.health.pool_jobs import ExtractMethodJob

    source = _PY.encode()
    outer = walk_file("a.py", "python", source).functions[0]
    finding = HealthFindingData(
        file_path="a.py",
        biomarker_type="large_method",
        severity=Severity.HIGH,
        function_name=outer.name,
        line_start=outer.start_line,
        line_end=outer.end_line,
        details={},
        health_impact=1.0,
    )
    sql = b"SELECT a.x FROM a, b;\n"
    return [
        (run_walk_job, WalkJob("a.py", "python", source, frozenset(), None, True)),
        (run_walk_job, WalkJob("q.sql", "sql", sql, frozenset(), None, True)),
        (run_extract_method_job, ExtractMethodJob("a.py", "python", "a.py", source, [finding])),
    ]


@pytest.mark.parametrize("index", range(3), ids=["walk", "sql_walk", "extract_method"])
def test_a_pool_worker_never_loads_the_database_layer(index: int) -> None:
    """Every spawned worker pays its imports again, in seconds and in memory."""
    script = textwrap.dedent(
        """
        import pickle, sys
        import repowise.core.pipeline.parse_pool
        fn, job = pickle.loads(sys.stdin.buffer.read())
        result = fn(job)
        # A failed detector returns no suggestion, and skips what it imports.
        assert not isinstance(result, tuple) or result[0]
        print("\\n".join(sorted(sys.modules)))
        """
    )
    done = subprocess.run(
        [sys.executable, "-c", script],
        input=pickle.dumps(_worker_jobs()[index]),
        capture_output=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr.decode()
    offenders = [
        name
        for name in done.stdout.decode().split()
        if name.split(".")[0] in ("sqlalchemy", "fastapi")
        or name.startswith(("repowise.core.persistence", "repowise.core.analysis.health.engine"))
    ]
    assert offenders == []
