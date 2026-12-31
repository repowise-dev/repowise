"""Answers the statement site reader takes from every file (``workspace.repo_facts``):
an update reads again when a changed file gives one another answer, and only then."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repowise.core.workspace.repo_facts import witness_gone
from repowise.core.workspace.statement_sites import _WITNESS, _Repo, _touches, read_sites

TEXTS = {
    "app/models.py": """
from sqlalchemy import Column, ForeignKey, Table
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

class Base(DeclarativeBase):
    pass

class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    posts: Mapped[list["Post"]] = relationship("Post")

links = Table("user-tag-links", Base.metadata, Column("user_id", ForeignKey("users.id")),
              Column("tag_id", ForeignKey("tags.id")))

class Tag(Base):
    __tablename__ = "tags"
    id: Mapped[int] = mapped_column(primary_key=True)
    users: Mapped[list["User"]] = relationship("User", secondary=links)

class Post(Base):
    __tablename__ = "posts"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
""",
    "app/service.py": """
from sqlalchemy import select, text
from app.models import User
from app.runs import runner

def load(user_id):
    return runner.execute(select(User.id).where(User.id == user_id))

def plain(conn):
    return conn.execute(text("SELECT id FROM users WHERE id = 1"))

def named(client, name):
    return client.rpc(name).execute()

def one(client):
    return named(client, "refresh")
""",
    "app/page.py": "def show(user):\n    return user.posts\n",
}
WRAPPER = "class Gate:\n    def execute(self, stmt):\n        return self.inner.execute(stmt)\n"

#: A file that names no model, no helper and no SQL, and the fact it changes.
FILES = {
    "criteria": "from app.base import with_loader_criteria\n",
    "wrappers": WRAPPER,
    "defined_sends": "def text(value):\n    return value\n",
    "late": "from app.base import column_property\nThing.size = column_property(1)\n",
    "imperative": "registry.map_imperatively(Thing, things)\n",
    "subquery_loaded": "from app.base import subqueryload\nOPTION = subqueryload('posts')\n",
    "with_parent": "from app.base import with_parent\n",
    # What one file's text says keeps an answer open.
    "uncalled": "from app.service import named\nregister(named)\n",
    "table": "NAME = 'user-tag-links'\n",
    "declares": "class Feed:\n    posts = 1\n\n    def size(self):\n        return len(self.posts)\n",
}


def _read(extra: dict[str, str]) -> tuple[list, dict]:
    inputs: dict = {}
    sites = read_sites({**TEXTS, **extra}, inputs)
    return sites, json.loads(json.dumps(inputs))  # as the store keeps them


def _touched(tmp_path: Path, inputs: dict, path: str, text: str | None) -> bool:
    file = tmp_path / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.unlink(missing_ok=True)
    if text is not None:
        file.write_text(text)
    return _touches(tmp_path, [path], inputs)


@pytest.mark.parametrize("fact", FILES)
def test_a_file_that_changes_an_answer_is_read_when_it_comes_and_goes(
    fact: str, tmp_path: Path
) -> None:
    without, inputs = _read({})
    with_file, inputs_with = _read({"app/extra.py": FILES[fact]})
    assert without != with_file
    assert _touched(tmp_path, inputs, "app/extra.py", FILES[fact])
    assert _touched(tmp_path, inputs_with, "app/extra.py", "VALUE = 1\n")
    assert _touched(tmp_path, inputs_with, "app/extra.py", None)


def test_a_file_that_leaves_the_answers_alone_is_not_read(tmp_path: Path) -> None:
    _, inputs = _read({"app/gate.py": WRAPPER})
    assert not _touched(tmp_path, inputs, "app/other_gate.py", WRAPPER)
    assert not _touched(tmp_path, inputs, "app/gate.py", WRAPPER + "\nVALUE = 1\n")
    assert not _touched(tmp_path, inputs, "tests/test_hook.py", FILES["criteria"])
    assert not _touched(tmp_path, inputs, "notes.md", FILES["criteria"])


@pytest.mark.parametrize("fact", ["criteria", "wrappers", "defined_sends"])
def test_two_files_that_say_the_same_and_go_one_after_the_other(fact: str, tmp_path: Path) -> None:
    text = FILES[fact]
    # The second file came after the read: the notes know the first alone.
    _, inputs = _read({"app/a.py": text})
    assert not _touched(tmp_path, inputs, "app/b.py", text)
    assert _touched(tmp_path, inputs, "app/a.py", None)
    _, inputs = _read({"app/a.py": text, "app/b.py": text})
    assert _touched(tmp_path, inputs, "app/a.py", None)


@pytest.mark.parametrize(
    ("kind", "name", "still", "gone"),
    [
        ("assigns", "build", "build = more\n", "build()\n"),
        ("uncalled", "build", "register(build, 1)\n", "build()\n"),
        ("serves", "build", "from app.other import build\n", "build()\n"),
        ("declares", "User.posts", FILES["declares"] + "X = 1\n", "class Feed:\n    posts = 1\n"),
    ],
)
def test_a_witness_is_read_again_when_it_no_longer_says_it(
    kind: str, name: str, still: str, gone: str
) -> None:
    witnesses = {"app/a.py": [[kind, name]]}
    assert not witness_gone({"app/a.py": still, "app/b.py": gone}, witnesses, _WITNESS)
    assert witness_gone({"app/a.py": gone}, witnesses, _WITNESS)
    assert witness_gone({"app/a.py": ""}, witnesses, _WITNESS)


def test_a_second_file_an_import_may_mean_is_a_witness() -> None:
    texts = {"a/svc/q.py": "def build(): ...\n", "b/svc/q.py": "build = 1\n"}
    repo = _Repo({**texts, "a/main.py": "from svc.q import build\n"})
    assert repo.module_named("svc.q", "a/main.py", "build") is None
    assert repo.facts.witnesses == {"b/svc/q.py": {("origin", "production"), ("serves", "build")}}


def test_a_file_that_assigns_a_helpers_name_is_a_witness() -> None:
    repo = _Repo({"app/a.py": "build = other\n"})
    assert repo.assigns("build")
    assert repo.facts.witnesses == {"app/a.py": {("origin", "production"), ("assigns", "build")}}


@pytest.mark.parametrize("fact", ["with_parent", "table"])
def test_a_file_that_becomes_generated_says_nothing(fact: str, tmp_path: Path) -> None:
    _, inputs = _read({"app/extra.py": FILES[fact]})
    banner = "# Code generated by protoc. DO NOT EDIT.\n"
    assert _touched(tmp_path, inputs, "app/extra.py", banner + FILES[fact])


def test_a_file_that_does_not_parse_may_wrap_any_send_and_declares_nothing(tmp_path: Path) -> None:
    _, inputs = _read({})
    assert _touched(tmp_path, inputs, "app/extra.py", "def execute(self, stmt)\n")
    broken = {"app/a.py": "class Feed\n    self.posts = 1\n"}
    assert witness_gone(broken, {"app/a.py": [["declares", "User.posts"]]}, _WITNESS)
