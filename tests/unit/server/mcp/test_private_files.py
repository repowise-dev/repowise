"""MCP tools serve ordinary files of the checkout and leave private ones out."""

from __future__ import annotations

import json
import subprocess

import pytest

from repowise.core.persistence import crud
from repowise.core.persistence.models import DecisionEvidence
from repowise.core.private_paths import NOT_SEARCHED
from repowise.server.mcp_server import (
    get_answer,
    get_context,
    get_overview,
    get_risk,
    get_symbol,
    get_why,
    search_codebase,
)
from repowise.server.mcp_server._line_hits import _listed_files, files_holding_each, scan_literal

PRIVATE = {
    ".env": "MODE_NAME=root-value\n",
    "config/.env.production": "MODE_NAME=production-value\n",
    "deploy/secrets.yaml": "MODE_NAME: yaml-value\n",
    ".repowise/.env": "MODE_NAME=index-value\n",
}
ORDINARY = {
    ".env.example": "MODE_NAME=choose-one\n",
    "src/env.py": 'import os\n\nMODE = os.environ["MODE_NAME"]\n',
    "secrets.py": "MODE_NAME = 1\n",
    ".github/workflows/ci.yml": "env:\n  MODE_NAME: ci\n",
}
SPELLINGS = [
    *PRIVATE,
    ".ENV",
    ".git/config",
    "./.repowise/../.repowise/.env",
    "src/../.env",
    ".env.",
    ".env::$DATA",
]


@pytest.fixture
def checkout(setup_mcp, tmp_path):
    for rel, text in {**PRIVATE, **ORDINARY}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    git = ["git", "-C", str(tmp_path), "-c", "user.name=Dev", "-c", "user.email=dev@example.com"]
    subprocess.run([*git, "init", "-q"], check=True)
    tracked = [p for p in {**PRIVATE, **ORDINARY} if p not in (".env", ".repowise/.env")]
    subprocess.run([*git, "add", "-f", *tracked], check=True, capture_output=True)
    subprocess.run([*git, "commit", "-qm", "seed"], check=True)
    return tmp_path


def _holds_no_value(reply) -> None:
    text = json.dumps(reply, default=str)
    for value in ("root-value", "production-value", "yaml-value", "index-value", "repositoryformat"):
        assert value not in text


@pytest.mark.parametrize("path", SPELLINGS)
async def test_a_private_path_gets_one_short_refusal(checkout, path):
    for symbol_id in (path, f"{path}:1-5", f"{path}:1", f"{path}::MODE_NAME"):
        reply = await get_symbol(symbol_id)
        _holds_no_value(reply)
        assert "is a private path" in reply["error"], symbol_id
    for include in (None, ["skeleton"], ["symbols"]):
        reply = await get_context([path], include=include)
        _holds_no_value(reply)
        (card,) = reply["targets"].values()
        assert "is a private path" in card["error"]


async def test_the_refusal_is_the_same_when_there_is_no_such_file(checkout):
    there = await get_symbol("config/.env.production:1-5")
    missing = await get_symbol("config/.env.missing:1-5")
    assert there["error"].replace("production", "missing") == missing["error"]


@pytest.mark.parametrize("path", ORDINARY)
async def test_an_ordinary_file_is_served(checkout, path):
    assert "MODE_NAME" in (await get_symbol(f"{path}:1-5"))["source"]
    card = (await get_context([path], include=["skeleton"]))["targets"][path]
    assert "MODE_NAME" in card["skeleton"]["text"]


async def test_a_variable_with_a_key_file_name_is_a_symbol(checkout):
    assert "is a private path" not in (await get_symbol("id_rsa"))["error"]
    # Before ``::`` it can only be a file.
    assert "is a private path" in (await get_symbol("id_rsa::Name"))["error"]


@pytest.mark.parametrize("query", ["MODE_NAME", r"MODE_\w+", r"[a-z]+-value"])
async def test_a_line_search_leaves_private_files_out(checkout, query):
    reply = await search_codebase(query)
    _holds_no_value(reply)
    assert not {row["path"] for row in reply.get("lines", ())} & set(PRIVATE)


async def test_a_line_search_lists_every_ordinary_match(checkout):
    reply = await search_codebase("MODE_NAME")
    assert {row["path"] for row in reply["lines"]} == set(ORDINARY)
    assert reply["complete"] is True


async def test_an_answer_quotes_no_private_file(checkout):
    _holds_no_value(await get_answer("What is MODE_NAME set to in config/.env.production?"))


def test_the_file_lists_hold_ordinary_files_only(checkout):
    assert set(_listed_files(checkout)) == set(ORDINARY)
    held, absent = files_holding_each(checkout, ["MODE_NAME", "production"])
    assert held["MODE_NAME"] == set(ORDINARY)
    assert held["production"] == set()
    assert absent == {"production"}


def test_a_scan_skips_a_private_file_and_a_link_to_one(checkout):
    try:
        (checkout / "notes.txt").symlink_to(checkout / ".env")
    except OSError:
        pytest.skip("this user cannot create symlinks")
    files = [".env", "notes.txt", "secrets.py"]
    rows, reasons = scan_literal(checkout, files, "MODE_NAME", True)
    assert [row["path"] for row in rows] == ["secrets.py"]
    assert reasons == []


@pytest.fixture
async def mined(checkout, session, setup_mcp):
    """Two accepted decisions an earlier index mined, one of them from a private file."""
    for word, path in (("private-words", "deploy/secrets.yaml"), ("ordinary-words", "secrets.py")):
        rec = await crud.upsert_decision(
            session,
            repository_id=setup_mcp,
            title=f"Keep {word} for the replica count",
            status="active",
            decision=f"Keep {word} for the replica count of the deployment.",
            rationale="The shared pool has two slots.",
            affected_files=[path, "secrets.py"],
            source="inline_marker",
            evidence_file=path,
        )
        for file in ("deploy/secrets.yaml", "secrets.py"):
            quote = "private-words" if file.startswith("deploy") else "ordinary-words"
            session.add(
                DecisionEvidence(
                    decision_id=rec.id,
                    source="inline_marker",
                    evidence_file=file,
                    evidence_commit=f"{word}-{file}"[:40],
                    source_quote=f"{quote} for the replica count",
                )
            )
        await crud.accept_decision(session, rec, accepter="dev", artifact="cli", evidence=["a1b2c3d"])
    await session.commit()


async def test_a_decision_mined_from_a_private_file_is_not_served(mined):
    question = "Why keep the replica count of the deployment?"
    replies = [
        await get_why("secrets.py"),
        await get_why(question),
        await get_why(targets=["secrets.py"]),
        await get_why(),
        await get_context(["secrets.py"], include=["decisions"]),
        await get_context(["deploy/secrets.yaml"], include=["decisions"]),
        await get_overview(),
        await get_risk(["secrets.py"]),
        await get_answer(question),
        await search_codebase(question),
    ]
    for i, reply in enumerate(replies):
        assert "private-words" not in json.dumps(reply, default=str), i
    for reply in replies[:3]:
        assert "ordinary-words" in json.dumps(reply, default=str)


@pytest.mark.parametrize("query", ["MODE_NAME", "production-value", "no_such_text_anywhere"])
async def test_a_line_search_always_says_what_it_does_not_search(checkout, query):
    reply = await search_codebase(query, mode="literal")
    assert reply["not_searched"] == NOT_SEARCHED
