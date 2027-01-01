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
TARGET = "class Target(Base):\n    pass\n"


@pytest.mark.parametrize(
    ("formats", "says"),
    [
        ("from shop.base import Base\n" + USED + TARGET, "base class `Base`"),
        ("from django.db import models\n" + USED + TARGET.replace("Base", "models.Model"), "`models.Model`"),
        ("Base = declarative_base()\n" + USED + TARGET, "base class `Base`"),
        (USED + TARGET.replace("Base", "declarative_base()"), "base class"),
        (HOOK + USED + TARGET, "base class `Base`"),
        (HOOK + "\n\nclass Middle(Base):\n    pass\n" + USED + TARGET.replace("Base", "Middle"), "`Middle`"),
        ("class Base:\n    __init_subclass__ = classmethod(add)\n" + USED + TARGET, "`Base`"),
        ("@plugin_base\nclass Base:\n    pass\n" + USED + TARGET, "base class `Base`"),
        ("from unittest import TestCase as Base\n" + USED + TARGET, "`Base`"),
        (USED + "class Target(metaclass=Registry):\n    pass\n", "metaclass"),
        ("class Base(\n    metaclass=Registry,\n):\n    pass\n" + USED + TARGET, "base class `Base`"),
        ("from shop import base\n" + USED + TARGET.replace("Base", "base.Target"), "`base.Target`"),
        (
            "try:\n    from shop.base import Base\nexcept ImportError:\n    class Base:\n        pass\n"
            + USED + TARGET,
            "`Base`",
        ),
        (  # a class inside another is not the one the name means
            "from shop.base import Base\n\n\nclass Other:\n    class Base:\n        pass\n" + USED + TARGET,
            "`Base`",
        ),
        ("import typing\n" + USED + TARGET.replace("Base", "typing.cast(type, x)"), "base class"),
        (USED + 'class Target(tag=":", metaclass=Registry):\n    pass\n', "metaclass"),
        ("from abc import *\n\nif x:\n    Base = make()\n" + USED + TARGET, "`Base`"),
        (  # the name is the standard one only when the first import works
            "try:\n    from abc import ABC as Base\nexcept ImportError:\n    from shop.base import Base\n"
            + USED + TARGET,
            "base class `Base`",
        ),
        ("from django.db import *\n" + USED + TARGET, "`Base`"),
    ],
)
def test_a_class_its_base_may_know_is_for_review(tmp_path, formats, says):
    finding = _found(tmp_path, "class Base:\n    pass\n", formats)

    assert finding.safe_to_delete is False
    assert says in finding.evidence[-1]
    assert finding.evidence[-1].endswith("may register it or list its subclasses")
    assert finding.confidence == 1.0


@pytest.mark.parametrize(
    "formats",
    [
        USED + "class Target:\n    pass\n",
        USED + "class Target(ValueError):\n    pass\n",
        "import enum\n" + USED + "class Target(enum.Enum):\n    A = 1\n",
        "from abc import ABC as Base\n" + USED + TARGET,
        "from typing_extensions import TypedDict\n" + USED + TARGET.replace("Base", "TypedDict"),
        "import collections.abc\n" + USED + TARGET.replace("Base", "collections.abc.Sized"),
        USED + "class Target(\n    ValueError,  # the loader's own\n):\n    pass\n",
        "from typing import Generic, TypeVar\n\nT = TypeVar('T')\n" + USED + TARGET.replace("Base", "Generic[T]"),
        "class Base(ValueError):\n    pass\n" + USED + TARGET,
    ],
)
def test_a_class_with_standard_or_plain_bases_stays_safe(tmp_path, formats):
    assert _found(tmp_path, "", formats).safe_to_delete is True


@pytest.mark.parametrize(
    ("scan", "safe"), [("Base", False), ("cls", False), ("Alias", False), ("Plugin", True)]
)
def test_a_scan_of_its_base_or_of_any_class_withholds_it(tmp_path, scan, safe):
    extra = {"shop/all.py": f"class Plugin:\n    pass\n\n\ndef every(cls):\n    return {scan}.__subclasses__()\n"}
    formats = "class Base:\n    pass\n" + USED + TARGET

    assert _found(tmp_path, "", formats, extra).safe_to_delete is safe


FALLBACK = "try:\n    from shop import Plugin\nexcept ImportError:\n    class Plugin:\n        pass"


@pytest.mark.parametrize("line", ["from shop.formats import Base as Plugin", "from shop import Plugin", FALLBACK])
def test_a_scan_under_an_imported_alias_is_a_scan_of_the_class(tmp_path, line):
    """Another file's class with the alias for a name does not hide it."""
    extra = {
        "shop/__init__.py": "from .formats import Base as Plugin\n",
        "shop/all.py": f"{line}\n\n\ndef every():\n    return Plugin.__subclasses__()\n",
        "other/plugins.py": "class Plugin:\n    pass\n",
    }
    formats = "class Base:\n    pass\n" + USED + TARGET

    assert _found(tmp_path, "", formats, extra).safe_to_delete is False


def test_a_package_named_like_a_standard_one_is_not_standard(tmp_path):
    formats = "from platform.base import Base\n" + USED + TARGET
    extra = {"platform/__init__.py": "", "platform/base.py": HOOK}

    assert _found(tmp_path, "", formats, extra).safe_to_delete is False


def test_a_very_deep_chain_of_bases_ends(tmp_path):
    chain = "class Base:\n    pass\n" + "".join(
        f"class B{n}({f'B{n - 1}' if n else 'Base'}):\n    pass\n" for n in range(1200)
    )

    found = _found(tmp_path, "", chain + USED + TARGET.replace("Base", "B1199"))

    assert found.safe_to_delete is True
