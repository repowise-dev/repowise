"""Tests for the pypi (pyproject / requirements) parser."""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion.external_systems import extract_external_systems, pypi


def _write(tmp_path: Path, rel: str, content: str) -> Path:
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


def test_non_utf8_pyproject_yields_nothing(tmp_path):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_bytes(b'[project]\nname = "caf\xe9"\ndependencies = ["httpx"]\n')
    assert pypi._parse_pyproject(pyproject, tmp_path) == []


def test_parses_pep621_dependencies(tmp_path):
    pyproject = _write(
        tmp_path,
        "pyproject.toml",
        """
[project]
name = "demo"
dependencies = [
    "fastapi>=0.100",
    "httpx[http2]>=0.27,<1",
]

[project.optional-dependencies]
dev = ["pytest>=7", "ruff>=0.5"]
""",
    )
    records = pypi.parse(pyproject, tmp_path)
    names = {r.name for r in records}
    assert {"fastapi", "httpx", "pytest", "ruff"} <= names

    fastapi = next(r for r in records if r.name == "fastapi")
    assert fastapi.is_dev_dep is False
    assert fastapi.category == "framework"

    pytest_rec = next(r for r in records if r.name == "pytest")
    assert pytest_rec.is_dev_dep is True
    assert pytest_rec.category == "tool"


def test_parses_poetry_layout(tmp_path):
    pyproject = _write(
        tmp_path,
        "pyproject.toml",
        """
[tool.poetry]
name = "demo"

[tool.poetry.dependencies]
python = "^3.11"
django = "^5.0"
stripe = {version = "^7.0"}

[tool.poetry.group.dev.dependencies]
black = "^24"
""",
    )
    records = pypi.parse(pyproject, tmp_path)
    by_name = {r.name: r for r in records}
    assert "django" in by_name and by_name["django"].category == "framework"
    assert "stripe" in by_name and by_name["stripe"].category == "service"
    assert by_name["black"].is_dev_dep is True
    assert "python" not in by_name  # explicit skip


def test_poetry_legacy_dev_dependencies_are_dev(tmp_path):
    pyproject = _write(
        tmp_path,
        "pyproject.toml",
        """
[tool.poetry]
name = "demo"

[tool.poetry.dev-dependencies]
pytest = "^7"
local = { path = "../local" }
""",
    )
    records = pypi.parse(pyproject, tmp_path)
    assert [(r.name, r.is_dev_dep) for r in records] == [("pytest", True)]


def test_dependency_groups_are_dev_dependencies(tmp_path):
    pyproject = _write(
        tmp_path,
        "pyproject.toml",
        """
[project]
name = "demo"
dependencies = ["httpx"]

[dependency-groups]
test = ["pytest>=8", "pytest-benchmark", "httpx"]
dev = [{include-group = "test"}, "ruff"]
""",
    )
    # The registry, build units and workspace matching leave groups out.
    assert [r.name for r in pypi.parse(pyproject, tmp_path)] == ["httpx"]
    records = pypi.parse(pyproject, tmp_path, dependency_groups=True)
    # A package the project declares to run keeps that record; an include-group entry names none.
    assert [(r.name, r.is_dev_dep) for r in records] == [
        ("httpx", False),
        ("pytest", True),
        ("pytest-benchmark", True),
        ("ruff", True),
    ]


def test_a_group_entry_spelled_otherwise_keeps_the_projects_record(tmp_path):
    pyproject = _write(
        tmp_path,
        "pyproject.toml",
        '[project]\nname = "demo"\ndependencies = ["my-package>=1"]\n'
        '[dependency-groups]\ntest = ["My_Package>=2", "pytest_benchmark", "pytest-benchmark"]\n',
    )
    records = pypi.parse(pyproject, tmp_path, dependency_groups=True)
    assert [(r.name, r.is_dev_dep) for r in records] == [("my-package", False), ("pytest_benchmark", True)]


def test_requirements_txt_not_in_utf8_yields_nothing(tmp_path):
    p = tmp_path / "requirements-dev.txt"
    p.write_bytes(b"# caf\xe9\npytest-benchmark\n")
    assert pypi.parse(p, tmp_path) == []


def test_requirements_txt(tmp_path):
    p = _write(
        tmp_path,
        "requirements.txt",
        "# comment\nfastapi==0.110\nrequests>=2  ; python_version > '3'\n-e .\n",
    )
    records = pypi.parse(p, tmp_path)
    names = {r.name for r in records}
    assert names == {"fastapi", "requests"}


def test_malformed_pyproject_returns_empty(tmp_path):
    p = _write(tmp_path, "pyproject.toml", "not [ valid toml")
    assert pypi.parse(p, tmp_path) == []


def test_npm_workspace_member_does_not_hide_a_pypi_dependency(tmp_path):
    _write(tmp_path, "package.json", '{"workspaces": ["packages/*"]}')
    _write(tmp_path, "packages/core/package.json", '{"name": "shared"}')
    _write(tmp_path, "packages/app/package.json", '{"dependencies": {"shared": "1.0.0"}}')
    _write(tmp_path, "requirements.txt", "shared==2.0.0\n")

    assert [(r.ecosystem, r.name) for r in extract_external_systems(tmp_path)] == [("pypi", "shared")]


def test_uv_workspace_members_not_external(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "app"\ndependencies = ["app-core", "httpx"]\n'
        '[tool.uv.workspace]\nmembers = ["packages/*"]\n',
        encoding="utf-8",
    )
    core = tmp_path / "packages" / "core"
    core.mkdir(parents=True)
    (core / "pyproject.toml").write_text(
        '[project]\nname = "app_core"\ndependencies = ["app"]\n', encoding="utf-8"
    )
    assert {r.name for r in extract_external_systems(tmp_path)} == {"httpx"}


def test_spaced_version_specifiers_markers_options_and_urls(tmp_path):
    _write(
        tmp_path,
        "pyproject.toml",
        """
[project]
name = "demo"
dependencies = [
    "requests >= 2.31",
    "httpx>=0.27",
    "rich >=13, <15",
    "uvicorn[standard] >= 0.30 ; python_version >= '3.11'",
    "mylib @ https://example.com/mylib.whl",
    "plainpkg",
]
""",
    )
    _write(
        tmp_path,
        "requirements.txt",
        "django == 4.2.1 --hash=sha256:abc123 # inline comment\n",
    )

    records = {(r.name, r.declared_in): r.version for r in extract_external_systems(tmp_path)}
    assert records[("requests", "pyproject.toml")] == ">=2.31"
    assert records[("httpx", "pyproject.toml")] == ">=0.27"
    assert records[("rich", "pyproject.toml")] == ">=13,<15"
    assert records[("uvicorn", "pyproject.toml")] == ">=0.30"
    assert records[("mylib", "pyproject.toml")] is None
    assert records[("plainpkg", "pyproject.toml")] is None
    assert records[("django", "requirements.txt")] == "==4.2.1"


def test_requirements_line_continuations(tmp_path):
    _write(
        tmp_path,
        "requirements.txt",
        "requests==2.31.0 \\\n"
        "    --hash=sha256:abc \\\n"
        "    --hash=sha256:def\n"
        "idna==3.7\\\n"
        "    --hash=sha256:ghi\n"
        "rich >=13, \\   \n"
        "    <15\n"
        "urllib3==2.0\\",
    )
    _write(
        tmp_path,
        "requirements-options.txt",
        "requests \\\n    --no-binary :all:\n",
    )

    records = {(r.name, r.declared_in): r.version for r in extract_external_systems(tmp_path)}
    assert records == {
        ("requests", "requirements.txt"): "==2.31.0",
        ("idna", "requirements.txt"): "==3.7",
        ("rich", "requirements.txt"): ">=13,<15",
        ("urllib3", "requirements.txt"): "==2.0",
        ("requests", "requirements-options.txt"): None,
    }


def test_requirements_continuations_follow_pip_comment_and_line_rules(tmp_path):
    # pip never continues a comment line, a comment line ends a continuation, continuation
    # depends on each physical line, and continued -r includes are not packages.
    (tmp_path / "requirements.txt").write_bytes(
        b"# Generated from C:\\work\\project\\\n"
        b"requests==2.31.0\n"
        b"django==4.2 \\\n"
        b"    # pinned by ops \\\n"
        b"flask==3.0.0\n"
        b"urllib3==2.0\\\\\n"
        b"\n"
        b"idna==3.7\n"
        b"-r \\\n"
        b"    other.txt\n"
        b"rich==13.0 \\\r\n"
        b"    --hash=sha256:abc\r\n"
    )

    records = {r.name: r.version for r in extract_external_systems(tmp_path)}
    assert records == {
        "requests": "==2.31.0",
        "django": "==4.2",
        "flask": "==3.0.0",
        "urllib3": "==2.0",
        "idna": "==3.7",
        "rich": "==13.0",
    }


def test_extras_after_a_space_are_not_part_of_the_version(tmp_path):
    _write(
        tmp_path,
        "pyproject.toml",
        """
[project]
name = "demo"
dependencies = [
    "requests [security, socks] >= 2.0",
    "httpx [http2]",
    "mylib [extra] @ https://example.com/mylib.whl",
]
""",
    )
    _write(tmp_path, "requirements.txt", "flask [async] == 3.0\n")

    records = {(r.name, r.declared_in): r.version for r in extract_external_systems(tmp_path)}
    assert records == {
        ("requests", "pyproject.toml"): ">=2.0",
        ("httpx", "pyproject.toml"): None,
        ("mylib", "pyproject.toml"): None,
        ("flask", "requirements.txt"): "==3.0",
    }
