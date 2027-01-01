"""An index judges the loops whose questions to the models get another answer, and no other.

Random edits to every file but the ones with the loops: models, mixins, re-exports.
"""

from __future__ import annotations

import random
from types import SimpleNamespace

import pytest

from repowise.core.analysis.health.complexity import FileComplexity
from repowise.core.analysis.health.complexity.models import PerfHit
from repowise.core.analysis.health.perf.lazy_load import collect_lazy_loads
from repowise.core.analysis.health.perf.loop_facts import LoopFacts
from repowise.core.analysis.health.perf.model_reads import files_answered_otherwise, model_reads
from repowise.core.analysis.health.perf.orm_models import build_model_index
from repowise.core.analysis.health.perf.table_scale import settle_small_table_loops

_LOOP = "\n\ndef names(db):\n    return [row.{attr}.name for row in {rows}]\n"


def _django(name: str, owner: str, base: str = "models.Model", more: str = "") -> str:
    return f"class {name}({base}):\n    owner = {owner}\n{more}\n\n"


_KEY = "models.ForeignKey(Owner, related_name='tickets')"
_HEAD = "from django.db import models\n\n\nclass Owner(models.Model):\n    pass\n\n\n"
_EAGER = (
    "class Joined(models.Manager):\n    def get_queryset(self):\n"
    "        return super().get_queryset().select_related('owner')\n\n\n"
)
_DJANGO = {
    "crm/models.py": [
        _HEAD + _django("Ticket", _KEY),
        _HEAD + _django("Ticket", _KEY.replace("(", " (", 1)),
        _HEAD + _django("Ticket", "models.IntegerField()"),
        _HEAD + _django("Ticket", _KEY.replace("ForeignKey", "ManyToManyField")),
        _HEAD + _EAGER + _django("Ticket", _KEY, more="    objects = Joined()\n"),
        _HEAD + _django("Ticket", _KEY, base="Tracked"),
        _HEAD + "class Ticket(Tracked):\n    pass\n",
        _HEAD + "class Ticket(:\n",
        "from crm.old import Ticket\n",
    ],
    "crm/urgent.py": [
        "from crm.models import Ticket\n\n\nclass Urgent(Ticket):\n    pass\n",
        "from crm.models import Ticket\n\n\nclass Urgent(Ticket):\n    pass\n# a ForeignKey(Owner)\n",
        "from crm.models import Ticket\n\n\nclass Urgent(Ticket):\n    objects = Joined()\n# get_queryset\n",
        _HEAD + _django("Urgent", _KEY),
    ],
    "crm/old.py": [
        _HEAD + _django("Ticket", _KEY) + _django("Tracked", _KEY),
        _HEAD + _django("Tracked", "models.IntegerField()"),
        _HEAD + _EAGER + _django("Tracked", _KEY, more="    objects = Joined()\n"),
        "A = 1\n",
    ],
    "loops/tickets.py": ["from crm.models import Ticket" + _LOOP.format(attr="owner", rows="Ticket.objects.all()")],
    "loops/urgent.py": ["from crm.urgent import Urgent" + _LOOP.format(attr="owner", rows="Urgent.objects.all()")],
    "loops/owners.py": ["from crm.models import Owner" + _LOOP.format(attr="tickets", rows="Owner.objects.all()")],
}  # fmt: skip

_BASE = "from sqlalchemy.orm import declarative_base, relationship\n\nBase = declarative_base()\n\n\n"
_OWNER = "    owner = relationship('Owner', lazy='{}')\n"


def _table(name: str, base: str = "Base", body: str = "", key: str = "note") -> str:
    return (
        f"class {name}({base}):\n    __tablename__ = '{name.lower()}s'\n"
        f"    id = Column(Integer)\n    {key} = Column(String)\n{body}\n\n"
    )


_LAZY, _JOINED = _OWNER.format("select"), _OWNER.format("joined")
_SQLALCHEMY = {
    "crm/tables.py": [
        _BASE + _table("Ticket", body=_LAZY),
        _BASE + _table("Ticket", body=_LAZY, key="file_path"),
        _BASE + _table("Ticket", body=_JOINED) + _table("Commit", key="commit_sha"),
        "from crm.mixins import Audited\n" + _BASE + _table("Ticket", "Audited, Base"),
        _BASE + _table("Owner", body="    all = relationship('Ticket', backref='owner')\n") + _table("Ticket"),
        _BASE + "class Ticket(:\n",
        "A = 1\n",
    ],
    "crm/old.py": [
        _BASE + _table("Ticket", body=_JOINED) + _table("File", key="file_path"),
        _BASE + _table("Ticket", body=_LAZY) + _table("Bill", body=_LAZY, key="commit_sha"),
        "from crm.tables import Ticket\n",
        "A = 1\n",
    ],
    "crm/models.py": [
        "from crm.tables import Ticket\n",
        "from crm.old import Ticket, Bill\n",
        "from crm.tables import *\n",
        "if FAST:\n    from fast import Ticket\nelse:\n    from crm.old import Ticket\n",
        "try:\n    from crm.tables import Ticket as Ticket, Ticket as Bill\nexcept ImportError:\n    Bill = 1\n",
        "class Ticket:\n    pass\n",
        "from crm.old import (\n",
    ],
    "crm/mixins.py": [
        "class Audited:\n    pass\n",
        "from crm.shared import Audited as Shared\n\n\nclass First(Shared):\n    pass\n\n\nclass Audited(First):\n    pass\n",
        f"class Audited:\n{_LAZY}",
    ],
    "crm/shared.py": [
        "from crm.relations import Relations\n\n\nclass Audited(Relations):\n    pass\n",
        "from crm.relations import Relations\n\n\nclass Audited:\n    pass\n",
    ],
    "crm/relations.py": [f"class Relations:\n{_LAZY}", f"class Relations:\n{_JOINED}"],
    "crm/meta.py": ["A = 1\n", "Ticket = Table('legacy', metadata, Column('id', Integer))\n"],
    "services/crm/models.py": ["A = 1\n", _BASE + _table("Bill", body=_LAZY), "from crm.old import Ticket\n"],
    "loops/tickets.py": ["from crm.models import Ticket" + _LOOP.format(attr="owner", rows="db.query(Ticket)")],
    "loops/bills.py": ["from crm.models import Bill" + _LOOP.format(attr="owner", rows="db.query(Bill)")],
    "loops/star.py": ["from crm.models import *" + _LOOP.format(attr="owner", rows="db.query(Ticket)")],
    "loops/own.py": [
        "from crm.mixins import Audited\n" + _BASE + _table("Own", "Audited, Base") + _LOOP.format(attr="owner", rows="db.query(Own)")
    ],
}  # fmt: skip


def _judge(index, paths, files, texts) -> dict[str, list]:
    """What the pass says of the loops at *paths*, each of which also reads two tables."""
    walked = []
    for path in sorted(paths):
        sized = LoopFacts(
            magnitude="grows_with_data",
            small_magnitude="bounded",
            read_tables=("Ticket", "bills") if "tickets" in path else ("Ticket",),
        )
        hits = FileComplexity(functions=[], classes=[])
        hits.perf_hits.append(PerfHit("io_in_loop", 1, "names", "db", loop=sized))
        walked.append((files[path], hits))
    collect_lazy_loads(walked, files.values(), read_source=texts.get, index=index)
    settle_small_table_loops(walked, index)
    return {pf.file_info.path: list(map(repr, hits.perf_hits)) for pf, hits in walked}


@pytest.mark.parametrize("versions", [_DJANGO, _SQLALCHEMY], ids=["django", "sqlalchemy"])
def test_no_edit_leaves_a_loop_judged_by_the_models_of_before(versions) -> None:
    rng = random.Random(8934)
    texts = {path: options[0].encode() for path, options in versions.items()}
    loops = {path for path in versions if path.startswith("loops/")}
    judged: dict[str, list] = {}
    reads: dict = {}
    again, seen = 0, set()
    for turn in range(400):
        if turn:
            path = rng.choice(sorted(versions.keys() - loops))
            texts.pop(path, None)
            if rng.random() > 0.1:
                texts[path] = rng.choice(versions[path]).encode()
        files = {
            path: SimpleNamespace(
                file_info=SimpleNamespace(path=path, abs_path=path, language="python")
            )
            for path in texts
        }
        index = build_model_index(files.values(), texts.get)
        moved = files_answered_otherwise(reads, index) if turn else loops
        judged |= _judge(index, moved, files, texts)
        reads |= model_reads(index, moved)
        again += len(moved)

        fresh = build_model_index(files.values(), texts.get)
        assert judged == _judge(fresh, loops, files, texts), (turn, path)
        assert reads == model_reads(fresh)
        seen.add(repr(sorted(judged.items())))
    # The edits do move the loops, and most of the time leave them.
    assert len(seen) > 5
    assert again < 400 * len(loops) / 2


@pytest.mark.parametrize("read", [1, 2, 3], ids=["index", "module", "loops"])
def test_a_loop_file_that_could_not_be_read_once_is_judged_again(read: int) -> None:
    """Its questions are not known, so no later answer could show that it moved."""
    texts = {
        "crm/tables.py": (_BASE + _table("Ticket", body=_LAZY)).encode(),
        "loops/tickets.py": _SQLALCHEMY["loops/tickets.py"][0]
        .replace("crm.models", "crm.tables")
        .encode(),
    }
    files = {
        path: SimpleNamespace(file_info=SimpleNamespace(path=path, abs_path=path, language="python"))
        for path in texts
    }
    loop, seen = "loops/tickets.py", []

    def failing(path: str) -> bytes | None:
        seen.append(path)
        return None if path == loop and seen.count(loop) == read else texts.get(path)

    index = build_model_index(files.values(), failing)
    walked = [(files[loop], FileComplexity(functions=[], classes=[]))]
    collect_lazy_loads(walked, files.values(), read_source=failing, index=index)
    assert seen.count(loop) >= read
    reads = model_reads(index, {loop})

    again = build_model_index(files.values(), texts.get)
    assert files_answered_otherwise(reads, again) == {loop}
    _judge(again, {loop}, files, texts)
    assert not files_answered_otherwise(model_reads(again, {loop}), again)


def test_a_loop_is_judged_again_only_when_what_it_reads_of_the_model_moves() -> None:
    """A new key to a model everybody reads adds a relation to it, which none of them reads."""
    texts = {path: options[0].encode() for path, options in _DJANGO.items()}
    texts["crm/old.py"] = b"A = 1\n"
    files = {
        path: SimpleNamespace(file_info=SimpleNamespace(path=path, abs_path=path, language="python"))
        for path in texts
    }
    index = build_model_index(files.values(), texts.get)
    loops = {path for path in texts if path.startswith("loops/")}
    _judge(index, loops, files, texts)
    reads = model_reads(index)

    def moved(path: str, text: str) -> set[str]:
        now = {**texts, path: text.encode()}
        return files_answered_otherwise(reads, build_model_index(files.values(), now.get))

    bill = _django("Bill", "models.ForeignKey(Owner, related_name='bills')")
    assert not moved("crm/old.py", _HEAD.replace("class Owner", "class Other") + bill)
    # Without the key to it, an owner has no ``tickets`` either.
    assert moved("crm/models.py", _DJANGO["crm/models.py"][2]) == loops - {"loops/urgent.py"}
