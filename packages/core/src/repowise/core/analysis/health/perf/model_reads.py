"""What the row loops of each file asked of the models, and the answers they got.

A loop is judged by models other files declare, and no edge from it shows which.
So an index keeps its questions, and an update asks them again: a file whose
loops would get another answer is judged again, whatever edit is the reason.
A question that leads to no model has an answer too, and so moves when one appears.

Limit: a model file that could not be read, but only while the index was built, reads as
one without models. The readers move with it, and move back in the next update.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from hashlib import blake2b
from typing import Any

import structlog

from .orm_models import ModelIndex
from .table_scale import TableScales, table_scales

log = structlog.get_logger(__name__)

#: Per file, per kind of question, each name asked and ``[where it leads, the answers]``:
#: one per attribute the loops read of a row, and one at ``""`` for the model itself.
ModelReads = dict[str, dict[str, dict[str, list[Any]]]]

#: The entry of a file whose questions are not known: judged again when it can be read.
UNKNOWN_READS: dict[str, dict[str, list[Any]]] = {"unread": {"": [None, {"": None}]}}


def model_reads(index: ModelIndex, paths: Collection[str] | None = None) -> ModelReads:
    """What the files judged with *index* asked of it, only those in *paths* when given."""
    answers = _Answers(index)
    out: ModelReads = {}
    for path, asked in index.asked.items():
        if paths is not None and path not in paths:
            continue
        entry = out[path] = {}
        for kind, name, attr in sorted(asked):
            names = entry.setdefault(kind, {})
            if name not in names:
                names[name] = [answers.leads(path, name) if kind == "sqlalchemy" else None, {}]
            leads, answered = names[name]
            answered[attr] = answers.of(path, kind, name, attr, leads)
    return out


def files_answered_otherwise(stored: ModelReads, index: ModelIndex) -> set[str]:
    """The files of *stored* one of whose questions *index* answers in another way."""
    answers = _Answers(index)
    return {
        path
        for path, entry in stored.items()
        if any(
            (now := answers.of(path, kind, name, attr, leads)) is None or now != then
            for kind, names in entry.items()
            for name, (leads, answered) in names.items()
            for attr, then in answered.items()
        )
    }


class _Answers:
    """The answers of one index, short enough to store. ``None`` is one it could not give,
    which counts as another one each time."""

    def __init__(self, index: ModelIndex) -> None:
        self._index = index
        self._scales: TableScales | None = None
        self._by_kind: Mapping[str, Callable[[str, str, str, Any], str | None]] = {
            "django": self._django,
            "sqlalchemy": self._sqlalchemy,
            "table": self._table,
            "unread": lambda *_: None,
        }

    def leads(self, path: str, name: str) -> Any:
        """Where the file at *path* takes *name* from, which its own text decides."""
        models = self._index.sqlalchemy
        if models is None:
            return None  # the file was not parsed: any model at all is another answer
        return models.leads(path, name)

    def of(self, path: str, kind: str, name: str, attr: str, leads: Any) -> str | None:
        try:
            return self._by_kind[kind](path, name, attr, leads)
        except Exception as exc:  # the loop is judged again
            log.debug("model_read_unanswered", path=path, name=name, error=str(exc))
            return None

    def _django(self, _path: str, name: str, attr: str, _leads: Any) -> str:
        if not self._index.django_model(name):
            return ""
        return _answer(attr, self._index.relations.get(name, {}))

    def _sqlalchemy(self, path: str, name: str, attr: str, leads: Any) -> str | None:
        models = self._index.sqlalchemy
        if models is None:
            return ""
        if leads is None:
            return None
        model = models.led_to(path, name, leads)
        # A name that is an alias types no loop (``lazy_load._Types``).
        if model is None or not model.mapped or model.name != name:
            return ""
        return _answer(attr, self._index.sqlalchemy_relations(model.key))

    def _table(self, _path: str, name: str, _attr: str, _leads: Any) -> str:
        if self._scales is None:
            self._scales = table_scales(self._index)
        return self._scales.classify(name) or ""


def _answer(attr: str, relations: Mapping[str, Any]) -> str:
    """That the model types a loop, or what its attribute *attr* is."""
    if not attr:
        return "model"
    relation = relations.get(attr)
    if relation is None:
        return ""
    return blake2b(repr(relation).encode(), digest_size=6).hexdigest()


__all__ = ["UNKNOWN_READS", "ModelReads", "files_answered_otherwise", "model_reads"]
