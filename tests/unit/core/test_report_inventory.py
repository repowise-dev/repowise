"""The ``inventory`` report section over the package-usage fixture index."""

from __future__ import annotations

from repowise.core.report.build import available_sections, collect_repo
from repowise.core.report.model import ReportContext
from tests.unit.core.inventory_fixture import REPO, session  # noqa: F401  (fixture)


async def test_inventory_report_section(session, tmp_path):  # noqa: F811
    sections = [(n, s) for n, s in available_sections() if n == "inventory"]
    _entry, (section,) = await collect_repo(ReportContext(session, REPO, tmp_path), sections)
    checks = {c["name"]: c for c in section["checks"]}
    assert checks["inventory"]["basis"] == "measured"
    assert "declared, no linked import: pypi:pyyaml" in checks["inventory"]["details"]
    # pytest is imported by a test file outside every component, so it is
    # test-only, not unlinked, and it carries its dev scope.
    assert "declared, no linked import: pypi:pytest" not in checks["inventory"]["details"]
    assert "test-only package: pypi:pytest" in checks["inventory"]["details"]
    packages = checks["inventory"]["data"]["packages"]
    assert packages["test_only"] == ["pypi:pytest", "pypi:requests"]
    assert packages["dev"] == ["pypi:pytest"]

    summary = checks["inventory:components"]
    assert summary["score"] is None  # descriptive, never scored
    assert "with a declared owner team: 2" in summary["reason"]
    # Every component's row stays in the JSON data.
    app = summary["data"]["components"]["app"]
    assert app["entry_points"] == ["src/app/main.py"]
    assert app["packages"] == [{"package_key": "pypi:requests", "files": 1, "dev": False}]

    # Only components with no declared owner team get an item of their own.
    assert "inventory:app" not in checks and "inventory:jobs" not in checks
    # src/, tests/ and scripts/ are layout, so each is a derived component.
    src = checks["inventory:src"]
    assert "no declared owner team" in src["reason"]
    assert "package: pypi:requests (1 file(s))" in src["details"]
    # The unassigned test file's import shows up as test-only on its component.
    assert "test-only package: pypi:pytest" in checks["inventory:scripts"]["details"]
    # Its basis says it was derived, as the component map counts it; the
    # catalog's components keep the summary row declared.
    assert src["basis"] == "inferred"
    assert summary["basis"] == "declared"
