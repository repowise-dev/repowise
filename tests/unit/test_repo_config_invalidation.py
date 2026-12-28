from __future__ import annotations

from pathlib import Path

import yaml

from repowise.core.repo_config import (
    changed_config_dependencies,
    config_dependency_fingerprints,
    health_scores_outdated,
)


def _write_config(repo: Path, **values: object) -> None:
    config_dir = repo / ".repowise"
    config_dir.mkdir(exist_ok=True)
    (config_dir / "config.yaml").write_text(
        yaml.safe_dump(values, sort_keys=False), encoding="utf-8"
    )


def test_dependency_fingerprints_classify_config_keys(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        commit_limit=1,
        follow_renames=False,
        exclude_patterns=[],
        provider="mock",
        enable_onboarding=True,
    )
    baseline = config_dependency_fingerprints(tmp_path)

    cases = [
        ("git_history", {"commit_limit": 5}),
        ("git_history", {"follow_renames": True}),
        ("traversal", {"exclude_patterns": ["generated/**"]}),
        ("generation", {"provider": "openai"}),
        ("generation", {"enable_onboarding": False}),
        ("generation", {"folder_coverage": ["src/core=1.0"]}),
        ("state_only", {"hooks": {"read_skeleton": False}}),
        ("state_only", {"editor_files": {"claude_md": False}}),
        ("state_only", {"editor_setup": False}),
        ("state_only", {"evidence": {"max_runs": 10}}),
        ("other", {"future_setting": True}),
    ]
    for expected, change in cases:
        values = {
            "commit_limit": 1,
            "follow_renames": False,
            "exclude_patterns": [],
            "provider": "mock",
            "enable_onboarding": True,
            **change,
        }
        _write_config(tmp_path, **values)
        current = config_dependency_fingerprints(tmp_path)
        assert changed_config_dependencies(baseline, current) == {expected}


def test_health_rules_only_invalidate_health(tmp_path: Path) -> None:
    _write_config(tmp_path, commit_limit=1)
    baseline = config_dependency_fingerprints(tmp_path)
    (tmp_path / ".repowise" / "health-rules.json").write_text(
        '{"disabled_biomarkers": ["ungoverned_hotspot"]}', encoding="utf-8"
    )

    assert changed_config_dependencies(baseline, config_dependency_fingerprints(tmp_path)) == {
        "health"
    }


def test_legacy_state_is_reported_as_unknown(tmp_path: Path) -> None:
    _write_config(tmp_path, commit_limit=1)
    assert changed_config_dependencies(None, config_dependency_fingerprints(tmp_path)) is None


def test_preloaded_config_preserves_tolerant_cli_fallback(tmp_path: Path) -> None:
    config_dir = tmp_path / ".repowise"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text("not: [valid", encoding="utf-8")

    fingerprints = config_dependency_fingerprints(tmp_path, config={})

    assert set(fingerprints) == {
        "traversal",
        "git_history",
        "health",
        "generation",
        "state_only",
        "other",
    }


def test_riskignore_patterns_only_invalidate_git_history(tmp_path: Path) -> None:
    """The commit rows are scored without ``.riskignore`` paths, so an edit re-walks them."""
    import subprocess

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    _write_config(tmp_path, commit_limit=1)
    baseline = config_dependency_fingerprints(tmp_path)

    # Comments alone exclude nothing, so the stored hashes still hold.
    (tmp_path / ".riskignore").write_text("# nothing yet\n", encoding="utf-8")
    assert config_dependency_fingerprints(tmp_path) == baseline

    (tmp_path / ".riskignore").write_text("docs/plans/**\n", encoding="utf-8")
    assert changed_config_dependencies(baseline, config_dependency_fingerprints(tmp_path)) == {
        "git_history"
    }


def test_linguist_marks_only_invalidate_health(tmp_path: Path) -> None:
    """They decide what is generated or vendored, and no file they name changes with them."""
    _write_config(tmp_path, commit_limit=1)
    baseline = config_dependency_fingerprints(tmp_path)

    attributes = tmp_path / ".gitattributes"
    attributes.write_text("* text=auto\n# api/** linguist-generated\n", encoding="utf-8")
    assert config_dependency_fingerprints(tmp_path) == baseline

    attributes.write_text("api/** linguist-generated\n", encoding="utf-8")
    marked = config_dependency_fingerprints(tmp_path)
    assert changed_config_dependencies(baseline, marked) == {"health"}

    # Only the marks count, not the rest of the file or of their line.
    attributes.write_text("* text=auto\napi/** -diff linguist-generated\n", encoding="utf-8")
    assert config_dependency_fingerprints(tmp_path) == marked


def test_a_config_that_does_not_parse_leaves_the_scores_as_they_are(tmp_path: Path) -> None:
    """A workspace asks this of every member, and one broken file must not stop the rest."""
    state = {"config_dependency_fingerprints": config_dependency_fingerprints(tmp_path)}
    assert not health_scores_outdated(tmp_path, state)
    (tmp_path / ".gitattributes").write_text("api/** linguist-generated\n", encoding="utf-8")
    assert health_scores_outdated(tmp_path, state)
    assert not health_scores_outdated(tmp_path, {})
    (tmp_path / ".repowise").mkdir(exist_ok=True)
    (tmp_path / ".repowise" / "config.yaml").write_text("exclude: [", encoding="utf-8")
    assert not health_scores_outdated(tmp_path, state)
