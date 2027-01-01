"""An unused Python class its base may know about is never safe to delete."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.pipeline.incremental import build_repo_graph

MAIN = "from shop.formats import used\n\n\ndef main():\n    print(used(1))\n\n\nmain()\n"
USED = "\n\ndef used(x):\n    return x\n\n\n"


def _found(root: Path, base: str, formats: str, extra: dict[str, str] | None = None):
    """The finding on the unused class ``Target`` of ``shop/formats.py``."""
    files = {
        "main.py": MAIN,
        "shop/__init__.py": "",
        "shop/base.py": base,
        "shop/formats.py": formats,
        **(extra or {}),
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _parsed, sources, builder, _s, _c = build_repo_graph(
        root, [], collect_sources=True, read_only=True
    )
    report = DeadCodeAnalyzer(
        builder.graph(),
        {},
        parsed_files=builder._parsed_files,
        source_map=sources,
        repo_root=root,
    ).analyze()
    (finding,) = [f for f in report.findings if f.symbol_name == "Target"]
    return finding


HOOK = "class Base:\n    def __init_subclass__(cls, **kw):\n        REGISTRY[cls.__name__] = cls\n"
FROM_BASE = "from shop.base import Base\n" + USED + "class Target(Base):\n    pass\n"


@pytest.mark.parametrize(
    ("base", "formats", "says"),
    [
        (f"REGISTRY = {{}}\n\n\n{HOOK}", FROM_BASE, "__init_subclass__"),
        (
            f"REGISTRY = {{}}\n\n\n{HOOK}\n\nclass Middle(Base):\n    pass\n",
            "import shop.base\n" + USED + "class Target(shop.base.Middle):\n    pass\n",
            "__init_subclass__",
        ),
        (
            "class Meta(type):\n    pass\n\n\nclass Base(metaclass=Meta):\n    pass\n",
            FROM_BASE,
            "metaclass `Meta`",
        ),
        (
            "class Meta(type):\n    pass\n",
            "from shop.base import Meta\n" + USED + "class Target(metaclass=Meta):\n    pass\n",
            "metaclass `Meta`",
        ),
        (
            "class Base:\n    pass\n\n\ndef every():\n    return Base.__subclasses__()\n",
            FROM_BASE,
            "`shop/base.py` finds classes with `__subclasses__`",
        ),
        (
            "from sqlalchemy.orm import declarative_base\n\nBase = declarative_base()\n",
            FROM_BASE,
            "`Base` was not found as a class",
        ),
        (
            "class Model:\n    pass\n",
            "from django.db import models\n" + USED + "class Target(models.Model):\n    pass\n",
            "`models.Model` was not found as a class",
        ),
        (  # a function's own import does not rename the module's
            HOOK,
            FROM_BASE + "\n\ndef helper():\n    from abc import ABC as Base\n    return Base\n",
            "__init_subclass__",
        ),
        (  # the class has one of two bodies
            f"if REGISTRY:\n    class Base:\n        pass\nelse:\n    {HOOK}".replace(
                "\n    def", "\n        def"
            ).replace("\n        REG", "\n            REG"),
            FROM_BASE,
            "__init_subclass__",
        ),
        ("class Base:\n    __init_subclass__ = classmethod(add)\n", FROM_BASE, "__init_subclass__"),
    ],
)
def test_a_class_its_base_may_know_is_for_review(tmp_path, base, formats, says):
    finding = _found(tmp_path, base, formats)

    assert finding.safe_to_delete is False
    assert says in finding.evidence[-1]
    assert finding.confidence == 1.0


@pytest.mark.parametrize(
    "formats",
    [
        USED + "class Target:\n    pass\n",
        USED + "class Target(ValueError):\n    pass\n",
        "import enum\n" + USED + "class Target(enum.Enum):\n    A = 1\n",
        "from abc import ABC, ABCMeta\n" + USED + "class Target(ABC, metaclass=ABCMeta):\n    pass\n",
        "from typing import Generic, TypeVar\n\nT = TypeVar('T')\n"
        + USED
        + "class Target(Generic[T]):\n    pass\n",
        "from pydantic import BaseModel\n" + USED + "class Target(BaseModel):\n    a: int\n",
        FROM_BASE,
    ],
)
def test_a_class_with_inert_bases_stays_safe(tmp_path, formats):
    finding = _found(tmp_path, "class Base:\n    pass\n", formats)

    assert finding.safe_to_delete is True


def test_a_base_this_python_cannot_parse_is_for_review(tmp_path):
    finding = _found(tmp_path, "class Base:\n    print 'old'\n", FROM_BASE)

    assert finding.safe_to_delete is False


def test_a_renamed_re_export_is_followed_past_a_class_of_the_same_name(tmp_path):
    extra = {
        "shop/api.py": "from .registry import Registering as Base\n",
        "shop/registry.py": HOOK.replace("class Base", "class Registering"),
    }
    formats = "from .api import Base\n" + USED + "class Target(Base):\n    pass\n"

    finding = _found(tmp_path, "class Base:\n    pass\n", formats, extra)

    assert finding.safe_to_delete is False
    assert "`Registering`" in finding.evidence[-1]


def test_a_comment_about_subclasses_withholds_nothing(tmp_path):
    base = "# Never call __subclasses__ here.\nclass Base:\n    pass\n"

    assert _found(tmp_path, base, FROM_BASE).safe_to_delete is True


def test_a_very_deep_chain_of_bases_is_for_review(tmp_path):
    chain = "class B0:\n    pass\n" + "".join(
        f"class B{n}(B{n - 1}):\n    pass\n" for n in range(1, 600)
    )

    assert _found(tmp_path, f"{chain}Base = B599\n", FROM_BASE).safe_to_delete is False
    deep = FROM_BASE.replace("Base", "B599")
    assert _found(tmp_path, chain, deep).safe_to_delete is False
