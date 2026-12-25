"""``new_duplication``: the clones a change introduces, matched against the index.

The issue's planted-copy scenario: a helper pasted under a new name reads
``clear`` from ``get_change_risk`` today, because the comparison drops the
withheld ``dry_violation`` and only looks at the changed files. The block
matches the changed files against the whole index instead, and counts a pair
only when the lines the change added cover at least half of the clone range
on one side.
"""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path

from repowise.core.analysis.change_health.analyzer import RevisionAnalysis, RevisionHealthAnalyzer
from repowise.core.analysis.change_health.service import ChangeHealthDeltaService, DeltaRequest
from repowise.core.analysis.health.engine import HealthAnalyzer
from repowise.core.analysis.health.source_reader import MappingSourceReader

from .conftest import Repo, python_complex

_ORIGINAL = "app/original.py"
_COPY = "app/copy.py"
_OTHER = "app/other.py"


def python_helper(name: str) -> str:
    """A 29-line env-file reader with varied lines, so it clones only its own copy.

    The generated ``python_complex`` guards repeat one shape, so they also
    clone each other inside one function; this helper does not.
    """
    body = [
        f"def {name}(path):",
        "    settings = {}",
        '    handle = open(path, encoding="utf-8")',
        "    for raw in handle:",
        "        line = raw.strip()",
        '        if not line or line.startswith("#"):',
        "            continue",
        '        key, _, val = line.partition("=")',
        "        key = key.strip()",
        "        val = val.strip().strip('\"')",
        '        if key.startswith("APP_"):',
        "            settings[key[4:].lower()] = val",
        '        elif key == "DEBUG":',
        '            settings["debug"] = val == "true"',
        '        elif key == "PORT":',
        '            settings["port"] = int(val)',
        '        elif key == "HOST":',
        '            settings["host"] = val',
        '        elif key == "RETRIES":',
        '            settings["retries"] = max(0, int(val))',
        "        else:",
        '            settings.setdefault("extra", {})[key] = val',
        "    handle.close()",
        '    if "port" not in settings:',
        '        settings["port"] = 8000',
        '    if "host" not in settings:',
        '        settings["host"] = "127.0.0.1"',
        '    settings["loaded_from"] = path',
        "    return settings",
    ]
    return "\n".join(body) + "\n"


def typescript_helper(name: str) -> str:
    """The same varied helper in TypeScript: the read is grammar-agnostic."""
    body = [
        f"export function {name}(path: string): Record<string, string> {{",
        "  const settings: Record<string, string> = {};",
        '  const text = readFileSync(path, "utf-8");',
        '  for (const raw of text.split("\\n")) {',
        "    const line = raw.trim();",
        '    if (!line || line.startsWith("#")) {',
        "      continue;",
        "    }",
        '    const eq = line.indexOf("=");',
        "    if (eq < 0) {",
        "      continue;",
        "    }",
        "    const key = line.slice(0, eq).trim();",
        '    const val = line.slice(eq + 1).trim().replace(/^"|"$/g, "");',
        '    if (key.startsWith("APP_")) {',
        "      settings[key.slice(4).toLowerCase()] = val;",
        '    } else if (key === "DEBUG") {',
        '      settings.debug = val === "true" ? "yes" : "no";',
        '    } else if (key === "PORT") {',
        "      settings.port = String(parseInt(val, 10));",
        '    } else if (key === "HOST") {',
        "      settings.host = val;",
        "    } else {",
        "      settings[key] = val;",
        "    }",
        "  }",
        '  if (!("port" in settings)) {',
        '    settings.port = "8000";',
        "  }",
        '  if (!("host" in settings)) {',
        '    settings.host = "127.0.0.1";',
        "  }",
        "  settings.loaded_from = path;",
        "  return settings;",
        "}",
    ]
    return "\n".join(body) + "\n"


def compare(repo: Repo, revspec: str | None = "HEAD", **kwargs):
    service = ChangeHealthDeltaService(repo_path=str(repo.path))
    return service.compare(DeltaRequest(str(repo.path), revspec, **kwargs))


def _write_clone_index(repo: Path, files: dict[str, str]) -> None:
    """A full health pass over *files*: writes the clone state to ``.repowise``."""
    sources = {path: (repo / path).read_bytes() for path in files}
    revision = RevisionHealthAnalyzer(repo_root=str(repo))
    parsed, usable = revision._parse(sources, RevisionAnalysis(), None)
    HealthAnalyzer(
        revision._graph(parsed, usable),
        parsed_files=parsed,
        repo_root=str(repo),
        source_reader=MappingSourceReader(usable),
        duplication_cache_dir=repo / ".repowise",
    ).analyze()


def _seed_with_index(repo: Repo, files: dict[str, str]) -> None:
    """Commit *files* plus a ``.gitignore`` for the index, then build the index."""
    repo.commit("seed", {".gitignore": ".repowise/\n", **files})
    _write_clone_index(Path(repo.path), files)


# -- the issue's scenario ---------------------------------------------------


def test_a_pasted_helper_under_a_new_name_is_listed(make_repo):
    repo = make_repo()
    _seed_with_index(
        repo,
        {_ORIGINAL: python_helper("load_env"), _OTHER: python_complex("other", 3)},
    )
    repo.commit("copy", {_COPY: python_helper("read_env")})

    delta = compare(repo)

    dup = delta.new_duplication
    assert dup is not None
    assert dup.status == "available"
    assert dup.pairs_total == 1
    assert len(dup.pairs) == 1
    pair = dup.pairs[0]
    assert pair.new_file == _COPY
    assert pair.existing_file == _ORIGINAL
    # The body is 29 lines; the renamed def line may or may not match, so the
    # range starts at line 1 or 2 and runs to the end of the function.
    assert pair.new_start_line in (1, 2)
    assert pair.new_end_line == 29
    assert pair.existing_start_line in (1, 2)
    assert pair.existing_end_line == 29
    assert pair.shared_lines >= 20
    # The block is separate from the scored delta: no finding is charged here,
    # and the verdict is whatever the scored comparison says on its own.
    assert all(f.biomarker_type != "dry_violation" for f in delta.findings)
    assert delta.status == "available"


def test_a_pasted_typescript_helper_is_listed(make_repo):
    """The issue's second copy: the read is grammar-agnostic, not Python-only."""
    repo = make_repo()
    _seed_with_index(
        repo,
        {"app/original.ts": typescript_helper("loadEnv"), "app/other.ts": "export const x = 1;\n"},
    )
    repo.commit("copy", {"app/copy.ts": typescript_helper("readEnv")})

    delta = compare(repo)

    dup = delta.new_duplication
    assert dup is not None
    assert dup.status == "available"
    assert dup.pairs_total == 1
    pair = dup.pairs[0]
    assert pair.new_file == "app/copy.ts"
    assert pair.existing_file == "app/original.ts"
    assert pair.new_start_line in (1, 2)
    assert pair.new_end_line == 35
    assert pair.shared_lines >= 20


def test_a_pre_existing_clone_is_not_new_duplication(make_repo):
    """A clone the change did not write stays out, even when its file changed."""
    repo = make_repo()
    _seed_with_index(
        repo,
        {
            "app/a.py": python_helper("run") + "\n\ndef other(value):\n    return value + 1\n",
            "app/b.py": python_helper("run"),
        },
    )
    # The edit adds an unrelated function; the pre-existing (run, run) clone
    # overlaps no added line inside a changed function.
    repo.commit(
        "extend",
        {
            "app/a.py": python_helper("run")
            + "\n\ndef other(value):\n    return value + 1\n"
            + "\n\ndef extra(value):\n    return value + 2\n"
        },
    )

    delta = compare(repo)

    dup = delta.new_duplication
    assert dup is not None
    assert dup.status == "available"
    assert dup.pairs_total == 0
    assert dup.pairs == ()


def test_a_one_line_brush_of_a_pre_existing_clone_is_not_new():
    """The P1: one added line inside a 29-line clone must not list the pair.

    The added lines must cover at least half of the clone range on the new
    side; a single line brushing a pre-existing clone is not a new clone,
    while a pasted helper -- most of whose lines the change wrote -- still is.
    """
    from repowise.core.analysis.change_health.new_duplication import _as_new_pair
    from repowise.core.analysis.health.duplication.detector import ClonePair

    pair = ClonePair(
        file_a="app/a.py",
        file_b="app/b.py",
        a_start_line=1,
        a_end_line=29,
        b_start_line=1,
        b_end_line=29,
        token_count=200,
    )
    # One added line brushing the clone: 1 of 29 lines is not a new clone.
    assert _as_new_pair(pair, {"app/a.py": {5}}) is None
    # Fourteen added lines still leave most of the clone unwritten.
    assert _as_new_pair(pair, {"app/a.py": set(range(1, 15))}) is None
    # Fifteen added lines cover over half the clone: the change wrote it.
    listed = _as_new_pair(pair, {"app/a.py": set(range(1, 16))})
    assert listed is not None
    assert listed.new_file == "app/a.py"
    assert listed.existing_file == "app/b.py"
    assert listed.shared_lines == 15


def test_a_comment_only_edit_inside_a_cloned_function_is_not_new_duplication(make_repo):
    """The P1 end to end: one added line brushing a pre-existing clone stays out.

    The comment is stripped by the clone detector, so the pre-existing clone
    is still found -- but the change wrote only one of its lines, so the pair
    is not new duplication.
    """
    repo = make_repo()
    _seed_with_index(
        repo,
        {"app/a.py": python_helper("run"), "app/b.py": python_helper("run")},
    )
    edited = python_helper("run").replace(
        "    settings = {}\n", "    settings = {}\n    # tuned for large env files\n", 1
    )
    repo.commit("comment", {"app/a.py": edited})

    delta = compare(repo)

    dup = delta.new_duplication
    assert dup is not None
    assert dup.status == "available"
    assert dup.pairs_total == 0
    assert dup.pairs == ()


def test_many_copies_are_capped_at_five(make_repo):
    repo = make_repo()
    _seed_with_index(repo, {_ORIGINAL: python_helper("load_env")})
    copies = {f"app/copy{i}.py": python_helper(f"read_env_{i}") for i in range(6)}
    repo.commit("copies", copies)

    delta = compare(repo)

    dup = delta.new_duplication
    assert dup is not None
    assert dup.status == "available"
    assert dup.pairs_total > 5
    assert len(dup.pairs) == 5
    assert all(pair.new_file.startswith("app/copy") for pair in dup.pairs)


# -- when the block cannot answer -------------------------------------------


def test_without_a_clone_index_the_block_says_so_and_the_verdict_stands(make_repo):
    repo = make_repo()
    repo.commit("seed", {"app.py": python_complex("stable", 1)})
    repo.commit("add", {"app.py": python_complex("stable", 1) + python_complex("tangle", 14)})

    delta = compare(repo)

    dup = delta.new_duplication
    assert dup is not None
    assert dup.status == "unavailable"
    assert dup.pairs == ()
    assert dup.pairs_total == 0
    assert "update" in dup.reason
    assert delta.status == "available"


def test_a_change_with_no_added_lines_in_a_function_reports_none(make_repo):
    """Deleting code cannot introduce duplication; no index read is needed."""
    repo = make_repo()
    repo.commit("seed", {"app.py": python_complex("tangle", 14)})
    repo.commit("simplify", {"app.py": python_complex("tangle", 1)})

    delta = compare(repo)

    dup = delta.new_duplication
    assert dup is not None
    assert dup.status == "available"
    assert dup.pairs_total == 0


# -- the wire shape ---------------------------------------------------------


def _change_risk_payload(repo: Repo, monkeypatch) -> dict:
    import asyncio
    import importlib
    from types import SimpleNamespace

    module = importlib.import_module("repowise.server.mcp_server.tool_change_risk")
    module._DELTA_SERVICES.clear()

    async def _context(_alias=None):
        return SimpleNamespace(path=str(repo.path), alias=None)

    monkeypatch.setattr(module, "_resolve_repo_context", _context)
    return asyncio.run(module.get_change_risk("HEAD", baseline=0))


def test_the_block_is_a_sibling_of_health_delta_not_part_of_it(make_repo, monkeypatch):
    repo = make_repo()
    _seed_with_index(
        repo,
        {_ORIGINAL: python_helper("load_env"), _OTHER: python_complex("other", 3)},
    )
    repo.commit("copy", {_COPY: python_helper("read_env")})

    result = _change_risk_payload(repo, monkeypatch)

    assert list(result)[:3] == ["directive", "health_delta", "new_duplication"]
    block = result["new_duplication"]
    assert block["status"] == "available"
    assert block["pairs_total"] == 1
    assert block["pairs"][0]["new_file"] == _COPY
    assert block["pairs"][0]["existing_file"] == _ORIGINAL
    assert "new_duplication" not in result["health_delta"]


def test_an_empty_available_block_is_left_out_of_the_payload(make_repo, monkeypatch):
    """Default responses never grow: no pairs and a working index add no key."""
    repo = make_repo()
    _seed_with_index(
        repo,
        {_ORIGINAL: python_helper("load_env"), _OTHER: python_complex("other", 3)},
    )
    fresh = (
        "\n\ndef scale(value, factor):\n"
        "    if factor < 0:\n"
        "        raise ValueError(factor)\n"
        "    return value * factor\n"
    )
    repo.commit("edit", {_OTHER: python_complex("other", 3) + fresh})

    dup = compare(repo).new_duplication
    assert dup is not None
    assert dup.status == "available"
    assert dup.pairs == ()

    result = _change_risk_payload(repo, monkeypatch)

    assert "new_duplication" not in result


def test_an_unavailable_block_is_left_out_of_the_payload(make_repo, monkeypatch):
    """No clone index: the block is unavailable, and the payload carries no key."""
    repo = make_repo()
    repo.commit("seed", {"app.py": python_complex("stable", 1)})
    repo.commit("add", {"app.py": python_complex("stable", 1) + python_complex("tangle", 14)})

    dup = compare(repo).new_duplication
    assert dup is not None
    assert dup.status == "unavailable"

    result = _change_risk_payload(repo, monkeypatch)

    assert "new_duplication" not in result


def test_a_comparison_without_the_clone_search_differs_in_nothing_else(make_repo):
    repo = make_repo()
    _seed_with_index(repo, {_ORIGINAL: python_helper("load_env")})
    repo.commit("copy", {_COPY: python_helper("read_env") + python_complex("copied", 6)})
    service = ChangeHealthDeltaService(repo_path=str(repo.path))

    without = service.compare(DeltaRequest(str(repo.path), "HEAD", find_clones=False))
    # The same service: the two requests must not share a cached answer.
    full = service.compare(DeltaRequest(str(repo.path), "HEAD"))

    assert without.new_duplication is None
    assert full.new_duplication.pairs
    assert without.findings
    skip = {"new_duplication", "timing_ms", "cache_hit"}
    names = [f.name for f in fields(full) if f.name not in skip]
    assert [getattr(without, n) for n in names] == [getattr(full, n) for n in names]
