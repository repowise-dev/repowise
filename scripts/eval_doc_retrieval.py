"""Measure whether document questions return their expected files.

    uv run python scripts/eval_doc_retrieval.py --repo .

Use a clean checkout with an existing mock index and a mock/keyless embedder.
An index built with `init --no-prose --embedder mock` names no provider, so set
REPOWISE_PROVIDER=mock for the run.
Synthesis records local costs under .repowise/ even with mock. A real provider
could incur charges, so this baseline only runs with mock. No score gates CI.

The live document scan sees scripts/ and untracked notes. For ordinary terms
it requires every matching file to be a document. This script itself contains
"founders", so MAINTAINERS.md can disappear from get_answer, and the other
questions' words do the same to their documents.
Excluding this script from scoring removes literal self-hits (e.g. p4-fusion)
but cannot undo its effect on retrieval. Keep the questions fixed across runs.

Rank counts distinct served files. Cited means present in the returned citations
list, which can include fallback paths. It does not assess the answer text.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

os.environ["REPOWISE_ANSWER_DISABLE_CACHE"] = "1"
os.environ.setdefault("REPOWISE_TELEMETRY_DISABLED", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

CASES = [
    ("How do I run repowise in an air-gapped network with zero egress?", "docs/start/OFFLINE.md"),
    ("How do I index a Perforce depot?", "docs/start/PERFORCE.md"),
    ("local semantic search with Ollama", "docs/start/OFFLINE.md"),
    ("seed an index for a long-lived git worktree", "docs/scale/WORKTREES.md"),
    ("p4-fusion", "docs/start/PERFORCE.md"),
    ("Which paths do the co-founders review?", "MAINTAINERS.md"),
    ("What does the roadmap say about deepening languages?", "ROADMAP.md"),
    # Read off the docs by hand: each document answers its question on its own.
    ("How do I opt out of telemetry?", "docs/reference/TELEMETRY.md"),
    ("How do I report a security vulnerability?", ".github/SECURITY.md"),
    ("keep the index fresh with a GitLab webhook", "docs/scale/AUTO_SYNC.md"),
    ("How do I set up the project MCP server for Codex?", "docs/agent/CODEX.md"),
    ("What makes a file a bug magnet?", "docs/layers/BUG_HISTORY.md"),
    ("What changes when I upgrade to 0.64.0?", "docs/reference/UPGRADING.md"),
    ("How do I index a large monorepo with its full history?", "docs/scale/LARGE_MONOREPOS.md"),
    ("How do I run the MCP server image in Docker?", "docker/README.md"),
    ("export the architecture as Structurizr DSL", "docs/architecture/structurizr-export.md"),
    ("How do I silence a documentation drift finding I mean to keep?", "docs/layers/DOC_DRIFT.md"),
    ("When is a module a knowledge silo?", "docs/layers/OWNERSHIP.md"),
    ("run the repowise quality gates in an Azure DevOps pipeline", "docs/start/CI.md"),
    ("How does distill shrink noisy command output for my agent?", "docs/agent/DISTILL.md"),
]
ARMS = ("get_answer", "search_codebase", 'search_codebase(kind="doc", limit=8)')
SCRIPT = "scripts/eval_doc_retrieval.py"


def _git(repo: Path, *args: str) -> str:
    return os.fsdecode(subprocess.check_output(["git", "-C", str(repo), *args]))


def _known_files(repo: Path) -> set[str]:
    if Path(_git(repo, "rev-parse", "--show-toplevel").strip()).resolve() != repo:
        raise ValueError("--repo must be the repository root")
    # Allow running the script itself before committing it.
    status = _git(repo, "status", "--porcelain", "-uall", "--", ".", f":(exclude){SCRIPT}")
    if status:
        raise ValueError("use a clean checkout, including untracked files")
    known = set(_git(repo, "ls-files", "-z").split("\0")) - {"", SCRIPT}
    for _, gold in CASES:
        if gold not in known or not (repo / gold).is_file():
            raise ValueError(f"missing tracked document: {gold}")
    return known


def _preflight(repo: Path):
    from repowise.core.persistence.database import get_configured_db_url, get_repo_db_path
    from repowise.core.providers.embedding.resolve import resolve_embedder_name
    from repowise.core.providers.llm.resolve import resolve_llm
    from repowise.server.mcp_server._meta import resolve_indexed_commit
    from repowise.server.mcp_server.tool_answer.synthesis import _resolve_provider_for_answer

    if get_configured_db_url() is not None:
        raise ValueError("unset REPOWISE_DB_URL and REPOWISE_DATABASE_URL to use the local index")
    db = get_repo_db_path(repo)
    if not db.is_file():
        raise ValueError(f"missing index: {db}")
    with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)) as conn:
        rows = conn.execute("SELECT local_path, head_commit FROM repositories LIMIT 2").fetchall()
        if len(rows) != 1 or Path(rows[0][0]).resolve() != repo:
            raise ValueError("expected one indexed repository matching --repo")
        if not conn.execute("SELECT 1 FROM page_fts LIMIT 1").fetchone():
            raise ValueError("empty full-text index")
        indexed = resolve_indexed_commit(rows[0][1], str(repo))
    if not indexed:
        raise ValueError("cannot determine indexed commit")
    head = _git(repo, "rev-parse", "HEAD").strip()
    print(f"HEAD={head} index={indexed} script_present={(repo / SCRIPT).is_file()}", file=sys.stderr)
    if head != indexed:
        print("Warning: index differs from HEAD; live results can differ.", file=sys.stderr)

    selection = resolve_llm(repo, autodetect=False)
    embedder, source = resolve_embedder_name(repo_path=repo, detect=False)
    if selection.provider != "mock" or embedder != "mock":
        raise ValueError("requires a mock provider and mock/keyless embedder")
    provider = _resolve_provider_for_answer(repo)
    if provider is None or provider.provider_name != "mock":
        raise ValueError("answer synthesis did not resolve to mock")
    print(
        f"provider=mock/{provider.model_name} ({selection.provider_source}) "
        f"embedder={embedder} ({source}) cache=off "
        f"MAX_MCP_OUTPUT_TOKENS={os.getenv('MAX_MCP_OUTPUT_TOKENS', 'default')}",
        file=sys.stderr,
    )
    return provider


@dataclass(frozen=True)
class Score:
    rank: int | None
    cited: bool | None
    empty: bool
    result_count: int
    doc_count: int

    def cell(self) -> str:
        position = self.rank or ("empty" if self.empty else "miss")
        citation = "N/A" if self.cited is None else "yes" if self.cited else "no"
        return f"{position}/{citation}"


def _score(response: dict, known: set[str], gold: str) -> Score:
    from repowise.core.support_paths import DOC_EXTENSIONS, classification_token
    from repowise.server.mcp_server._page_paths import hit_file_path
    from tests.unit.server.mcp.test_retrieval_guard import served_files

    served = served_files(response, known)
    rank = served.index(gold) + 1 if gold in served else None
    cited = None
    if "citations" in response:
        citations = response["citations"]
        if not isinstance(citations, list) or not all(isinstance(p, str) for p in citations):
            raise ValueError("invalid citations")
        cited = gold in served_files({"citations": citations}, known)
    # The doc filter can also return generated pages. Count only result rows
    # backed by tracked document files, independent of candidates and lines.
    results = response.get("results", [])
    docs = sum(
        1 for hit in results
        if (path := hit_file_path(hit)) in known and classification_token(path) in DOC_EXTENSIONS
    )
    return Score(rank, cited, not served and not results, len(results), docs)


async def _measure(known: set[str]) -> list[list[Score | None]]:
    from repowise.server.mcp_server import get_answer, search_codebase, tool_middleware

    answer = tool_middleware(get_answer)
    search = tool_middleware(search_codebase)
    rows = []
    for number, (question, gold) in enumerate(CASES, 1):
        row = []
        calls = (
            (answer, {"question": question}),
            (search, {"query": question}),
            (search, {"query": question, "kind": "doc", "limit": 8}),
        )
        for arm, (handler, kwargs) in zip(ARMS, calls, strict=True):
            try:
                response = await handler(**kwargs)
                if not isinstance(response, dict) or not response:
                    raise ValueError("invalid MCP response")
                if "error" in response or response.get("degraded"):
                    raise ValueError(response.get("error") or response["degraded"])
                if handler is search and not isinstance(response.get("results"), list):
                    raise ValueError("missing search results")
                if handler is answer and "answer" not in response:
                    raise ValueError("missing answer")
                row.append(_score(response, known, gold))
            except Exception as exc:
                print(f"Question {number}, {arm}: {type(exc).__name__}: {exc}", file=sys.stderr)
                row.append(None)
        rows.append(row)
    return rows


async def _evaluate(repo: Path, known: set[str], provider):
    from repowise.server.mcp_server import _server, _state

    previous = _state._repo_path, _state._force_single_repo
    _state._repo_path, _state._force_single_repo = str(repo), True
    try:
        # The server tears down after yield. Exit normally even on cancellation,
        # then propagate the exception once the engine and stores are closed.
        failure = None
        async with _server._lifespan(None):
            try:
                if _state._serving_no_index or not _state._served_repo_id:
                    raise RuntimeError("MCP could not open the requested index")
                ready = _state._vector_store_ready
                if ready is not None:
                    await asyncio.wait_for(ready.wait(), timeout=60)
                if _state._vector_store_errors or (_state._embedder_status or {}).get("degraded"):
                    raise RuntimeError("vector store failed to load")
                # Pin the checked provider even if credentials exist elsewhere.
                with _state.serving(None, answer_provider=provider, telemetry=False):
                    rows = await _measure(known)
            except BaseException as exc:
                failure = exc
        if failure is not None:
            raise failure
        return rows
    finally:
        _state._repo_path, _state._force_single_repo = previous


def _render(rows: list[list[Score | None]]) -> int:
    incomplete = any(None in row for row in rows)
    if incomplete:
        print("**Incomplete run — do not use as a baseline.**")
    print("| # | Question | Gold doc | Answer rank/cited | Search rank/cited | Doc@8 rank/cited |")
    print("|---|---|---|---|---|---|")
    for number, ((question, gold), row) in enumerate(zip(CASES, rows, strict=True), 1):
        cells = " | ".join(score.cell() if score else "ERROR" for score in row)
        print(f"| {number} | {question} | `{gold}` | {cells} |")
    if incomplete:
        return 1

    print("\n| Arm | Gold@5 | Gold anywhere | Gold cited | Citation N/A | Doc rows / results |")
    print("|---|---|---|---|---|---|")
    for arm, column in zip(ARMS, zip(*rows, strict=True), strict=True):
        scores = [s for s in column if s is not None]
        top = sum(s.rank is not None and s.rank <= 5 for s in scores)
        hits = sum(s.rank is not None for s in scores)
        available = [s.cited for s in scores if s.cited is not None]
        cited = f"{sum(available)}/{len(available)}" if available else "N/A"
        n = len(scores)
        docs = "N/A" if arm == "get_answer" else (
            f"{sum(s.doc_count for s in scores)}/{sum(s.result_count for s in scores)}"
        )
        print(f"| `{arm}` | {top}/{n} | {hits}/{n} | {cited} | {n - len(available)} | {docs} |")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True, help="indexed checkout root")
    repo = parser.parse_args().repo.resolve()
    try:
        known = _known_files(repo)
        provider = _preflight(repo)
        return _render(asyncio.run(_evaluate(repo, known, provider)))
    except KeyboardInterrupt:
        print("Measurement interrupted", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"Measurement failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
