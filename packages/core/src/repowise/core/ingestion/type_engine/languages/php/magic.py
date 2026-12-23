"""Members that PHP frameworks give a class and no code declares."""

from __future__ import annotations

from ...types import Type
from .program import Program


def magic(_program: Program, _t: Type, _name: str) -> Type | None:
    return None
