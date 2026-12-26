"""GET /api/code-search — grep-style search over every indexed repo's checkout."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest
from httpx import AsyncClient

from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GraphNode
from repowise.server.services.code_search import (
    MAX_LINE_CHARS,
    SearchOptions,
    clip_line,
    compile_matcher,
    is_hidden_path,
)


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _write_tree(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, newline="")


async def _record_indexed(app, repo_id: str, node_ids) -> None:
    """A repo is searched once indexed: at least one file node recorded."""
    async with get_session(app.state.session_factory) as session:
        session.add_all(
            GraphNode(repository_id=repo_id, node_type="file", language="python", node_id=n)
            for n in node_ids
        )


async def _make_repo(
    client: AsyncClient,
    app,
    tmp_path: Path,
    name: str,
    files: dict[str, str],
    *,
    indexed: tuple[str, ...] = (),
    untracked: dict[str, str] | None = None,
    git: bool = True,
) -> dict:
    root = tmp_path / name
    root.mkdir()
    _write_tree(root, files)
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    _write_tree(root, untracked or {})

    resp = await client.post(
        "/api/repos",
        json={"index": False, "name": name, "local_path": str(root)},
    )
    assert resp.status_code == 201, resp.text
    repo = resp.json()
    if not git:
        # Registration needs a git checkout; one that lost its .git later is
        # searched by walking the directory.
        shutil.rmtree(root / ".git")
    await _record_indexed(app, repo["id"], indexed or (next(iter(files)),))
    return repo


@pytest.mark.asyncio
async def test_content_search_spans_every_repo(client: AsyncClient, app, tmp_path: Path) -> None:
    alpha = await _make_repo(
        client,
        app,
        tmp_path,
        "alpha",
        {"src/pay.py": "def refund_order():\n    return 1\n", "README.md": "nothing\n"},
        indexed=("src/pay.py",),
    )
    beta = await _make_repo(
        client,
        app,
        tmp_path,
        "beta",
        {"lib/api.ts": "export const x = refund_order();\n", "other.txt": "x\n"},
        indexed=("other.txt",),
    )

    resp = await client.get("/api/code-search", params={"q": "refund_order"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    hits = {(r["repo_name"], r["file_path"]) for r in body["results"]}
    assert hits == {("alpha", "src/pay.py"), ("beta", "lib/api.ts")}
    first = body["results"][0]
    assert first["repo_id"] == alpha["id"]
    assert first["indexed"] is True
    assert first["matches"][0]["line"] == 1
    start, end = first["matches"][0]["ranges"][0]
    assert first["matches"][0]["text"][start:end] == "refund_order"
    beta_hit = next(r for r in body["results"] if r["repo_id"] == beta["id"])
    assert beta_hit["indexed"] is False
    assert {s["repo_name"] for s in body["repos"]} == {"alpha", "beta"}
    assert body["truncated"] is False


@pytest.mark.asyncio
async def test_repos_filter_limits_the_search(client: AsyncClient, app, tmp_path: Path) -> None:
    alpha = await _make_repo(client, app, tmp_path, "alpha", {"a.py": "needle\n"})
    await _make_repo(client, app, tmp_path, "beta", {"b.py": "needle\n"})

    resp = await client.get("/api/code-search", params={"q": "needle", "repos": alpha["id"]})
    assert resp.status_code == 200
    assert [r["file_path"] for r in resp.json()["results"]] == ["a.py"]

    by_name = await client.get("/api/code-search", params={"q": "needle", "repos": "beta"})
    assert [r["file_path"] for r in by_name.json()["results"]] == ["b.py"]


@pytest.mark.asyncio
async def test_case_regex_and_whole_word(client: AsyncClient, app, tmp_path: Path) -> None:
    await _make_repo(
        client,
        app,
        tmp_path,
        "alpha",
        {"a.py": "Token = 1\ntokenize()\nTOKEN_X = 2\n"},
    )

    async def lines(**params) -> list[int]:
        resp = await client.get("/api/code-search", params={"q": "token", **params})
        assert resp.status_code == 200, resp.text
        return [m["line"] for r in resp.json()["results"] for m in r["matches"]]

    assert await lines() == [1, 2, 3]
    assert await lines(case_sensitive="true") == [2]
    assert await lines(whole_word="true") == [1]

    resp = await client.get("/api/code-search", params={"q": r"^TOKEN_\w+", "regex": "true"})
    assert [m["line"] for m in resp.json()["results"][0]["matches"]] == [3]


@pytest.mark.asyncio
async def test_invalid_regex_is_a_400(client: AsyncClient, app, tmp_path: Path) -> None:
    await _make_repo(client, app, tmp_path, "alpha", {"a.py": "x\n"})
    resp = await client.get("/api/code-search", params={"q": "foo(", "regex": "true"})
    assert resp.status_code == 400
    assert "regular expression" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_path_mode_ranks_file_names_first(client: AsyncClient, app, tmp_path: Path) -> None:
    await _make_repo(
        client,
        app,
        tmp_path,
        "alpha",
        {
            "billing/readme.md": "x\n",
            "src/billing.py": "x\n",
            "src/other.py": "x\n",
        },
    )
    resp = await client.get("/api/code-search", params={"q": "billing", "mode": "path"})
    body = resp.json()
    assert [r["file_path"] for r in body["results"]] == ["src/billing.py", "billing/readme.md"]
    first = body["results"][0]
    start, end = first["path_ranges"][0]
    assert first["file_path"][start:end] == "billing"
    assert first["matches"] == []


@pytest.mark.asyncio
async def test_path_glob_filters_both_modes(client: AsyncClient, app, tmp_path: Path) -> None:
    await _make_repo(
        client,
        app,
        tmp_path,
        "alpha",
        {"src/a.py": "needle\n", "src/b.ts": "needle\n", "docs/c.py": "needle\n"},
    )
    resp = await client.get("/api/code-search", params={"q": "needle", "path_glob": "*.py"})
    assert sorted(r["file_path"] for r in resp.json()["results"]) == ["docs/c.py", "src/a.py"]

    resp = await client.get("/api/code-search", params={"q": "needle", "path_glob": "src/**"})
    assert sorted(r["file_path"] for r in resp.json()["results"]) == ["src/a.py", "src/b.ts"]

    resp = await client.get(
        "/api/code-search", params={"q": "a", "mode": "path", "path_glob": "src/**"}
    )
    assert [r["file_path"] for r in resp.json()["results"]] == ["src/a.py"]


@pytest.mark.asyncio
async def test_leading_slash_glob_agrees_across_modes(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    await _make_repo(
        client, app, tmp_path, "alpha", {"src/a.py": "needle\n", "lib/src/b.py": "needle\n"}
    )
    for mode, q in (("content", "needle"), ("path", "py")):
        resp = await client.get(
            "/api/code-search", params={"q": q, "mode": mode, "path_glob": "/src/*.py"}
        )
        assert [r["file_path"] for r in resp.json()["results"]] == ["src/a.py"], mode


@pytest.mark.asyncio
async def test_pcre_syntax_python_rejects_still_searches(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    await _make_repo(client, app, tmp_path, "alpha", {"a.py": "order_id = 42\n"})
    # ``(?<name>...)`` is PCRE, not Python ``re``: git decides, no highlight.
    resp = await client.get("/api/code-search", params={"q": r"(?<num>\d+)", "regex": "true"})
    assert resp.status_code == 200, resp.text
    match = resp.json()["results"][0]["matches"][0]
    assert match["line"] == 1
    assert match["ranges"] == []


@pytest.mark.asyncio
async def test_pcre_syntax_a_checkout_without_git_cannot_read_fails_only_that_repo(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    await _make_repo(client, app, tmp_path, "alpha", {"a.py": "order_id = 42\n"})
    await _make_repo(client, app, tmp_path, "beta", {"b.py": "order_id = 7\n"}, git=False)
    resp = await client.get("/api/code-search", params={"q": r"(?<num>\d+)", "regex": "true"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [r["file_path"] for r in body["results"]] == ["a.py"]
    status = {r["repo_name"]: r for r in body["repos"]}
    assert status["alpha"]["error"] is None
    assert "no git" in status["beta"]["error"]


@pytest.mark.asyncio
async def test_invalid_regex_is_a_400_when_no_checkout_has_git(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    await _make_repo(client, app, tmp_path, "beta", {"b.py": "x\n"}, git=False)
    resp = await client.get("/api/code-search", params={"q": "foo(", "regex": "true"})
    assert resp.status_code == 400
    assert "regular expression" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_invalid_regex_is_a_400_in_path_mode_and_with_no_repo(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    resp = await client.get("/api/code-search", params={"q": "foo(", "regex": "true"})
    assert resp.status_code == 400
    await _make_repo(client, app, tmp_path, "alpha", {"a.py": "x\n"})
    resp = await client.get(
        "/api/code-search", params={"q": "foo(", "regex": "true", "mode": "path"}
    )
    assert resp.status_code == 400
    assert "regular expression" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_a_line_past_the_stream_limit_does_not_fail_the_repo(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    bundle = "x" * 200_000 + "needle" + "y" * 200_000
    await _make_repo(
        client, app, tmp_path, "alpha", {"dist/app.min.js": bundle + "\n", "z.py": "needle\n"}
    )
    resp = await client.get("/api/code-search", params={"q": "needle"})
    body = resp.json()
    assert body["repos"][0]["error"] is None
    assert sorted(r["file_path"] for r in body["results"]) == ["dist/app.min.js", "z.py"]
    long_line = body["results"][0]["matches"][0]
    assert len(long_line["text"]) <= MAX_LINE_CHARS + 2
    start, end = long_line["ranges"][0]
    assert long_line["text"][start:end] == "needle"


@pytest.mark.asyncio
async def test_ere_fallback_without_pcre_is_flagged(
    client: AsyncClient, app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.server.services import code_search as service

    real_run_git = service._run_git

    async def no_pcre(root, args):
        if "-P" in args:
            return await asyncio.create_subprocess_exec(
                "sh",
                "-c",
                "echo 'fatal: cannot use Perl-compatible regexes when not compiled"
                " with USE_LIBPCRE' >&2; exit 128",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        return await real_run_git(root, args)

    monkeypatch.setattr(service, "_run_git", no_pcre)
    await _make_repo(client, app, tmp_path, "alpha", {"a.py": "needle\n"})
    resp = await client.get("/api/code-search", params={"q": "need(le)", "regex": "true"})
    body = resp.json()
    assert [r["file_path"] for r in body["results"]] == ["a.py"]
    assert body["repos"][0]["error"] is None
    assert "POSIX extended" in body["repos"][0]["notice"]


@pytest.mark.parametrize("git", [True, False], ids=["git", "walk"])
@pytest.mark.asyncio
async def test_counts_every_matching_line_past_the_cap(
    client: AsyncClient, app, tmp_path: Path, git: bool
) -> None:
    await _make_repo(client, app, tmp_path, "alpha", {"a.py": "hit\n" * 25}, git=git)
    resp = await client.get("/api/code-search", params={"q": "hit", "max_lines_per_file": 10})
    body = resp.json()
    hit = body["results"][0]
    assert len(hit["matches"]) == 10
    assert hit["more_matches"] is True
    assert hit["match_count"] == 25
    assert body["total_matches"] == 25
    assert body["repos"][0]["matches"] == 25


@pytest.mark.parametrize("git", [True, False], ids=["git", "walk"])
@pytest.mark.asyncio
async def test_line_numbers_count_newlines_only(
    client: AsyncClient, app, tmp_path: Path, git: bool
) -> None:
    # A form feed and U+2028 are not line breaks for git grep or an editor.
    text = "one\x0cstill one\nline two \u2028 still two\nneedle\n"
    await _make_repo(client, app, tmp_path, "alpha", {"a.txt": text}, git=git)
    resp = await client.get("/api/code-search", params={"q": "needle"})
    assert [m["line"] for m in resp.json()["results"][0]["matches"]] == [3]


@pytest.mark.parametrize("git", [True, False], ids=["git", "walk"])
@pytest.mark.asyncio
async def test_whole_word_accepts_a_non_word_edge(
    client: AsyncClient, app, tmp_path: Path, git: bool
) -> None:
    await _make_repo(
        client, app, tmp_path, "alpha", {"a.py": "x = a .foo\ny = a.foobar\n"}, git=git
    )
    resp = await client.get("/api/code-search", params={"q": ".foo", "whole_word": "true"})
    matches = resp.json()["results"][0]["matches"]
    assert [m["line"] for m in matches] == [1]
    start, end = matches[0]["ranges"][0]
    assert matches[0]["text"][start:end] == ".foo"


@pytest.mark.asyncio
async def test_walk_never_follows_a_link_out_of_the_checkout(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "notes.txt").write_text("needle outside\n")
    (outside / "secret.txt").write_text("needle outside\n")
    await _make_repo(client, app, tmp_path, "alpha", {"a.py": "needle\n"}, git=False)
    root = tmp_path / "alpha"
    (root / "docs").symlink_to(outside, target_is_directory=True)
    (root / "secret.txt").symlink_to(outside / "secret.txt")
    resp = await client.get("/api/code-search", params={"q": "needle"})
    assert [r["file_path"] for r in resp.json()["results"]] == ["a.py"]


@pytest.mark.asyncio
async def test_a_failed_index_lookup_is_said_not_read_as_unindexed(
    client: AsyncClient, app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.server.routers import code_search as route

    async def broken(*_args, **_kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(route, "_indexed_paths", broken)
    await _make_repo(client, app, tmp_path, "alpha", {"a.py": "needle\n"})
    resp = await client.get("/api/code-search", params={"q": "needle"})
    body = resp.json()
    # The hit stands, without a link, and the status says why.
    assert [(r["file_path"], r["indexed"]) for r in body["results"]] == [("a.py", False)]
    assert body["repos"][0]["error"] is None
    assert "could not read the index" in body["repos"][0]["notice"]


@pytest.mark.asyncio
async def test_never_returns_secrets_or_untracked_files(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    await _make_repo(
        client,
        app,
        tmp_path,
        "alpha",
        {
            "app.py": "API_KEY = load()\n",
            # Tracked by mistake, still never served.
            "config/.env": "API_KEY=sk-live\n",
            "deploy/secrets.yaml": "API_KEY: x\n",
        },
        untracked={"scratch.py": "API_KEY = 'untracked'\n"},
    )
    resp = await client.get("/api/code-search", params={"q": "API_KEY"})
    assert [r["file_path"] for r in resp.json()["results"]] == ["app.py"]

    resp = await client.get("/api/code-search", params={"q": "env", "mode": "path"})
    assert resp.json()["results"] == []


@pytest.mark.asyncio
async def test_honours_repowise_ignore(client: AsyncClient, app, tmp_path: Path) -> None:
    await _make_repo(
        client,
        app,
        tmp_path,
        "alpha",
        {"keep.py": "needle\n", "vendor/lib.py": "needle\n", ".repowiseIgnore": "vendor/\n"},
    )
    resp = await client.get("/api/code-search", params={"q": "needle"})
    assert [r["file_path"] for r in resp.json()["results"]] == ["keep.py"]


@pytest.mark.asyncio
async def test_unreadable_exclusion_rules_fail_that_repo_only(
    client: AsyncClient, app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rules that cannot be read must not let excluded files through."""
    from repowise.core import exclusion

    await _make_repo(client, app, tmp_path, "alpha", {"a.py": "needle\n"})
    await _make_repo(client, app, tmp_path, "beta", {"b.py": "needle\n"})
    real = exclusion.build_exclude_spec

    def build(root):
        if Path(root).name == "alpha":
            raise OSError("rules unreadable")
        return real(root)

    monkeypatch.setattr(exclusion, "build_exclude_spec", build)
    body = (await client.get("/api/code-search", params={"q": "needle"})).json()
    assert [r["file_path"] for r in body["results"]] == ["b.py"]
    errors = {s["repo_name"]: s["error"] for s in body["repos"]}
    assert "rules unreadable" in errors["alpha"]
    assert errors["beta"] is None


@pytest.mark.asyncio
async def test_caps_files_and_lines(client: AsyncClient, app, tmp_path: Path) -> None:
    files = {f"f{i:02}.py": "hit\n" * 5 for i in range(6)}
    await _make_repo(client, app, tmp_path, "alpha", files)
    resp = await client.get(
        "/api/code-search", params={"q": "hit", "limit": 3, "max_lines_per_file": 2}
    )
    body = resp.json()
    assert len(body["results"]) == 3
    assert body["truncated"] is True
    assert all(len(r["matches"]) == 2 and r["more_matches"] for r in body["results"])


@pytest.mark.asyncio
async def test_unindexed_repo_is_not_searched(client: AsyncClient, app, tmp_path: Path) -> None:
    root = tmp_path / "raw"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "a.py").write_text("needle\n")
    resp = await client.post(
        "/api/repos", json={"index": False, "name": "raw", "local_path": str(root)}
    )
    assert resp.status_code == 201
    resp = await client.get("/api/code-search", params={"q": "needle"})
    assert resp.status_code == 200
    assert resp.json()["results"] == []
    assert resp.json()["repos"] == []


def test_hidden_paths() -> None:
    assert is_hidden_path(".git/config")
    assert is_hidden_path(".repowise/.env")
    assert is_hidden_path("a/b/.ENV.local")
    assert is_hidden_path("deploy/id_rsa")
    assert not is_hidden_path(".github/workflows/ci.yml")
    assert not is_hidden_path("src/environment.py")


def test_clip_line_keeps_the_match_visible() -> None:
    text = "x" * 1000 + "needle" + "y" * 1000
    matcher = compile_matcher(SearchOptions(query="needle"))
    ranges = [(m.start(), m.end()) for m in matcher.finditer(text)]
    shown, clipped = clip_line(text, ranges)
    assert len(shown) <= MAX_LINE_CHARS + 2
    start, end = clipped[0]
    assert shown[start:end] == "needle"
