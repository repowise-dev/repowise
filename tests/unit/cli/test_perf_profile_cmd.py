"""``repowise perf profile`` against a small real index, with a stand-in profiler."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.commands import perf_profile_cmd
from repowise.cli.commands.perf_cmd import perf_group
from repowise.core.evidence.profile_command import ProfilePlan, ProfileRefusal
from repowise.core.persistence.models import FunctionFact, Repository
from tests.unit.cli.test_evidence_cmd import _db, _indexed_copy

#: Writes a repowise-evidence-v1 profile of ``src/app.py::build`` to the path it is given.
_WRITE_PROFILE = (
    "import json,sys;json.dump({'format':'repowise-evidence-v1','kind':'profile','value_kind':'wall',"
    "'unit':'samples','total':100,'repo_self':80,'waits':0,'libraries':20,"
    "'symbols':[{'path':'src/app.py','function':'build','line':1,'self':80,'total':100,'self_samples':80,'total_samples':100}]},"
    "open(sys.argv[1],'w'))"
)


@pytest.fixture
def repo(tmp_path: Path, tmp_path_factory, monkeypatch: pytest.MonkeyPatch) -> Path:
    head = _indexed_copy(tmp_path, tmp_path_factory)

    async def at_head(session) -> None:
        # Indexed at HEAD with the function's body known, so its row reads current and ranks.
        (await session.get(Repository, "r1")).head_commit = head
        session.add(
            FunctionFact(
                repository_id="r1",
                symbol_id="src/app.py::build",
                body_digest="d" * 32,
                lineage_id="L" * 16,
            )
        )

    _db(tmp_path, at_head)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    return tmp_path


def _stand_in(monkeypatch: pytest.MonkeyPatch, root: Path, *, exit_code: int = 0) -> None:
    """Plan every command as a run that writes a v1 profile, timed as a quick python call."""
    profile = ".repowise/app-build.json"
    plan = ProfilePlan(
        language="python",
        profiler="stand-in",
        run=(sys.executable, "-c", _WRITE_PROFILE + f";sys.exit({exit_code})", str(root / profile)),
        profile=profile,
        input_format="repowise-evidence-v1",
        value_kind=None,
        workload="app build",
        workload_class="entry_point",
        timed=(sys.executable, "-c", "pass"),
    )
    monkeypatch.setattr(perf_profile_cmd, "_plan", lambda *_a, **_k: plan)


def _profile(*args: str):
    return CliRunner(mix_stderr=False).invoke(perf_group, ["profile", *args])


def test_one_command_profiles_stores_shows_the_rows_and_saves_a_baseline(repo, monkeypatch) -> None:
    _stand_in(monkeypatch, repo)

    result = _profile("--runs", "4", "--format", "json", "--", "app", "build")

    assert result.exit_code == 0, (result.stdout, result.stderr)
    doc = json.loads(result.stdout)
    assert doc["status"] == "profiled" and doc["class"] == "entry_point"
    assert doc["evidence"]["stored"] is True and doc["evidence"]["matched"] == 1
    (row,) = doc["measured"]["measured"]["rows"]
    assert row["symbol_id"] == "src/app.py::build"
    assert doc["baseline"]["name"] == "before" and doc["baseline"]["kept"] is False
    assert doc["baseline"]["runs"] == 4
    (step,) = doc["next_call"]["steps"]
    assert step["run"].startswith("repowise perf measure --against before -- ")
    # The run stores the command without the profiler, so its verify line reruns it.
    assert (repo / ".repowise" / "perf" / "before.json").is_file()

    # Profiled again before the fix, the baseline of the same command is kept.
    again = json.loads(_profile("--runs", "4", "--format", "json", "--", "app", "build").stdout)
    assert again["baseline"]["kept"] is True
    assert any("Kept baseline 'before'" in n for n in again["notes"])


def test_a_failed_run_is_never_stored(repo, monkeypatch) -> None:
    _stand_in(monkeypatch, repo, exit_code=3)

    result = _profile("--format", "json", "--", "app", "build")

    assert result.exit_code == 2
    doc = json.loads(result.stdout)
    assert doc["status"] == "command_failed" and "exited 3" in doc["message"]
    assert not (repo / ".repowise" / "perf" / "before.json").exists()


def test_no_baseline_profiles_and_stores_only(repo, monkeypatch) -> None:
    _stand_in(monkeypatch, repo)

    doc = json.loads(_profile("--no-baseline", "--format", "json", "--", "app", "build").stdout)

    assert doc["status"] == "profiled" and doc["baseline"] is None and doc["next_call"] is None


def test_a_refusal_says_what_to_install_and_runs_nothing(repo, monkeypatch) -> None:
    refusal = ProfileRefusal(
        "profiler_missing", "py-spy is not on PATH", install=("python -m pip install py-spy",)
    )
    monkeypatch.setattr(perf_profile_cmd, "_plan", lambda *_a, **_k: refusal)

    result = _profile("--format", "json", "--", "pytest")

    assert result.exit_code == 2
    assert json.loads(result.stdout) == {
        "status": "profiler_missing",
        "message": "py-spy is not on PATH",
        "install": ["python -m pip install py-spy"],
    }


def test_without_an_index_nothing_runs(tmp_path: Path, monkeypatch) -> None:
    import git as gitpython

    gitpython.Repo.init(tmp_path).close()
    (tmp_path / "a.txt").write_text("x")
    repo = gitpython.Repo(tmp_path)
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "A")
        cw.set_value("user", "email", "a@example.com")
    repo.index.add(["a.txt"])
    repo.index.commit("init")
    repo.close()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)

    result = _profile("--format", "json", "--", "python", "app.py")

    assert result.exit_code == 2
    doc = json.loads(result.stdout)
    assert doc["status"] == "no_index" and "repowise init" in doc["message"]


def test_a_baseline_saved_without_the_check_asked_for_is_replaced(repo, monkeypatch) -> None:
    _stand_in(monkeypatch, repo)
    first = _profile("--runs", "4", "--format", "json", "--", "app", "build")
    assert json.loads(first.stdout)["baseline"]["check"] is None

    check = "git --version"
    again = json.loads(
        _profile("--runs", "4", "--check", check, "--format", "json", "--", "app", "build").stdout
    )

    # Kept, --against would skip the check this run passed.
    assert again["baseline"]["kept"] is False and again["baseline"]["check"] == check
    assert any("Replaced baseline 'before'" in n for n in again["notes"])
