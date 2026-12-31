"""Edits after which a loop nobody edited is judged by another model: the update must
equal a fresh index.

A case is the first commit, then steps. ``commit`` and ``write`` take files (``None``
deletes), ``update`` takes flags, ``repair`` leaves the marker of a failed git persist.
``stands`` says whether a fresh index has the finding at the start and at the end, so a
case that moves nothing fails too.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest

from .test_update_moved_bars import (
    _does_not_parse,
    _findings,
    _of_health,
    _Repo,
    _shown,
)
from .update_parity.store_compare import compare

_INDEX = ("update", "--index-only", "--no-workspace", "--no-agents")
_DOCS = ("update", "--docs", "--provider", "mock", "--no-workspace", "--no-agents")
_TREE = (*_INDEX, "--working-tree")

_KEY = "models.ForeignKey(Owner, on_delete=models.CASCADE)"
_DJANGO = (
    "from django.db import models\n\n\nclass Owner(models.Model):\n"
    "    name = models.CharField(max_length=20)\n\n\n"
    "class Ticket(models.Model):\n    owner = {}\n"
)
_LAZY, _PLAIN = _DJANGO.format(_KEY), _DJANGO.format("models.IntegerField()")
_EXTRA = "\n\nclass Extra(models.Model):\n    n = models.IntegerField()\n"

_HEAD = (
    "from sqlalchemy import Column, ForeignKey, Integer\n"
    "from sqlalchemy.orm import declarative_base, relationship\n\nBase = declarative_base()\n\n\n"
    "class Owner(Base):\n    __tablename__ = 'owners'\n    id = Column(Integer, primary_key=True)\n\n\n"
)
_BODY = (
    "    __tablename__ = 'tickets'\n    id = Column(Integer, primary_key=True)\n"
    "    owner_id = Column(ForeignKey('owners.id'))\n"
)
_OWNER = "    owner = relationship('Owner', lazy='{}')\n"
_SELECT = f"{_HEAD}class Ticket(Base):\n{_BODY}{_OWNER.format('select')}"
_MIXED = f"from crm.mixins import Audited\n{_HEAD}class Ticket(Audited, Base):\n{_BODY}"
_RELATION = f"from sqlalchemy.orm import relationship\n\n\nclass {{}}:\n{_OWNER.format('select')}"
_EMPTY = "class Audited:\n    pass\n"


def _reader(rows: str, takes: str = "from crm.models import Ticket") -> str:
    return (
        f"{takes}\n\n\ndef owners(db):\n    names = []\n    for ticket in {rows}:\n"
        "        names.append(ticket.owner.name)\n    return names\n"
    )


_DJ = _reader("Ticket.objects.all()")
_SA = _reader("db.query(Ticket).all()")


def _other(n: int) -> tuple[str, dict]:
    return "commit", {"crm/other.py": f"A = {n}\n"}


def _undone(path: str, committed: str | None, uncommitted: str, flags: tuple) -> list[tuple]:
    """An uncommitted text an update read, beside a commit, and that is gone at the next."""
    return [
        _other(1), ("write", {path: uncommitted}), ("update", _TREE),
        ("write", {path: committed}), _other(2), ("update", flags),
    ]  # fmt: skip


_CASES = {
    # The last run read a text no commit has.
    "undone-relation-plain-update": (
        {"crm/models.py": _PLAIN, "crm/tickets.py": _DJ},
        _undone("crm/models.py", _PLAIN, _LAZY, _INDEX),
        (False, False),
    ),
    "undone-mixin": (
        {"crm/mixins.py": _EMPTY, "crm/models.py": _MIXED, "crm/tickets.py": _SA},
        _undone("crm/mixins.py", _EMPTY, _RELATION.format("Audited"), _TREE),
        (False, False),
    ),
    "first-index-of-uncommitted-work": (
        {"crm/models.py": _PLAIN, "crm/tickets.py": _DJ},
        [("write", {"crm/models.py": _LAZY}), ("init", ()),
         ("commit", {"crm/models.py": _PLAIN + _EXTRA}), ("update", _INDEX)],
        (False, False),
    ),
    # The base of the diff is older than the index.
    "docs-update-after-an-index-only-one": (
        {"crm/models.py": _PLAIN, "crm/tickets.py": _DJ},
        [("commit", {"crm/models.py": _LAZY}), ("update", _INDEX),
         ("commit", {"crm/models.py": _PLAIN + _EXTRA}), ("update", _DOCS)],
        (False, False),
    ),
    "update-after-a-failed-git-persist": (
        {"crm/models.py": _PLAIN, "crm/tickets.py": _DJ},
        [("commit", {"crm/models.py": _LAZY}), ("update", _INDEX), ("repair", ()),
         ("commit", {"crm/models.py": _PLAIN + _EXTRA}), ("update", _INDEX)],
        (False, False),
    ),
    # What the edits do to the answers is in tests/unit/health/test_model_reads.py.
    "a-star-import-between-goes": (
        {"crm/tables.py": _SELECT, "crm/models.py": "from crm.tables import *\n", "crm/tickets.py": _SA},
        [("commit", {"crm/models.py": None}), ("update", _INDEX)],
        (True, False),
    ),
}  # fmt: skip


@pytest.mark.parametrize(("files", "steps", "stands"), _CASES.values(), ids=_CASES.keys())
def test_a_reader_is_judged_by_the_model_of_now(tmp_path, monkeypatch, files, steps, stands) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({"crm/__init__.py": "", **files})
    state = repo.path / ".repowise" / "state.json"
    found = ("lazy_load_in_loop", "crm/tickets.py")
    if ("init", ()) not in steps:
        assert (found in _findings(repo.init())) is stands[0]
    first = _git_head(repo)
    for step, what in steps:
        if step == "commit":
            repo.commit(what)
        elif step == "write":
            repo.write(what)
        elif step == "init":
            repo.init()
        elif step == "repair":
            marker = {"from_commit": first, "steps": ["Git persist"]}
            state.write_text(
                json.dumps({**json.loads(state.read_text("utf-8")), "pending_repair": marker}), "utf-8"
            )
        else:
            repo.run(repo.path, what)
    store, fresh = repo.path / ".repowise", repo.fresh()
    different = [d for d in compare(store, fresh)[0] if _of_health(d)]
    assert (found in _findings(fresh)) is stands[1]
    assert not different, _shown(different)


@pytest.mark.parametrize("known", [True, False], ids=["", "an-index-without-the-questions"])
def test_a_reader_that_did_not_parse_once_still_follows_its_model(
    tmp_path, monkeypatch, known
) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({"crm/__init__.py": "", "crm/models.py": _LAZY, "crm/tickets.py": _DJ})
    store = repo.init()
    if not known:
        with closing(sqlite3.connect(store / "wiki.db")) as db:
            db.execute("DELETE FROM read_snapshots WHERE kind = 'model_reads'")
            db.commit()
    with monkeypatch.context() as patched:
        _does_not_parse(patched, "crm/tickets.py")
        repo.commit({"crm/other.py": "A = 1\n"})
        repo.run(repo.path, _INDEX)
    different, findings = repo.follow({"crm/models.py": _PLAIN})
    assert ("lazy_load_in_loop", "crm/tickets.py") not in findings
    assert not different, _shown(different)


def _git_head(repo: _Repo) -> str:
    import subprocess

    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo.path, check=True, capture_output=True, text=True
    ).stdout.strip()
