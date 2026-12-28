"""An update with nothing to do does not load the code that reads or scores files.

It runs after every pull and in every scheduled job, and importing that code took
longer than its own work. The packages named here load their members on first use;
one eager import anywhere on this path brings a whole family back.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from .test_update_up_to_date_lock import _git, _indexed_repo

#: What only an update with a changed file needs.
_ON_DEMAND = (
    "repowise.core.analysis.health.biomarkers.registry",
    "repowise.core.analysis.health.engine",
    "repowise.core.generation.page_generator.core",
    "repowise.core.ingestion.framework_edges",
    "repowise.core.workspace.extractors.data",
    "repowise.core.workspace.extractors.http.extractor",
    "repowise.core.workspace.extractors.topic",
)

_UPDATE = """
import sys
from click.testing import CliRunner
from repowise.cli.main import cli

result = CliRunner().invoke(cli, ["update", sys.argv[1], "--no-workspace"])
assert result.exit_code == 0, result.output
assert "Already up to date" in result.output, result.output
print("LOADED", *(name for name in sys.argv[2:] if name in sys.modules))
"""


def _loaded(repo: Path) -> list[str]:
    """Which of ``_ON_DEMAND`` a fresh process loads to update *repo*."""
    done = subprocess.run(
        [sys.executable, "-c", _UPDATE, str(repo), *_ON_DEMAND],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip().splitlines()[-1].split()[1:]


def test_an_update_without_a_change_reads_no_code(tmp_path: Path) -> None:
    repo, _ = _indexed_repo(tmp_path)
    (repo / ".git" / "info" / "exclude").write_text(".repowise/\n")
    # The first run fills what the bare index above does not store.
    _loaded(repo)

    assert _loaded(repo) == []
    assert _git(repo, "status", "--porcelain") == ""
