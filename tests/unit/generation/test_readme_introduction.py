"""What the overview without a model quotes as the project's own introduction."""

from __future__ import annotations

import pytest

from repowise.core.generation.onboarding.introduction import introduction

_SAYS = "Lens is a small viewer that opens images from the terminal."
_GENERIC = "Lens gives you a `Vec<T>` of images, documented at <https://lens.dev>."


@pytest.mark.parametrize(
    ("readme", "text", "span"),
    [
        (f"# Lens\n\n[![ci](a.svg)](b)\n[![x]][y]\n\n{_SAYS}\n", _SAYS, (6, 6)),
        (f"Lens\n====\n{_SAYS}\n\nIt is fast.\n", f"{_SAYS}\n\nIt is fast.", (3, 5)),
        (f"# Lens\n\n> Try the cloud, it needs no server at all today.\n\n{_SAYS}\n\n## Use\n", _SAYS, (5, 5)),
        (f"<h1>Lens</h1>\n<p>\n  <i>{_SAYS}</i>\n  <a href='x'>Join us</a>\n</p>\n", _SAYS, (3, 3)),
        (
            "<p>\nLens is a <b>small</b> viewer\nfor terminal users.\n</p>\n",
            "Lens is a small viewer\nfor terminal users.",
            (2, 3),
        ),
        (f"# Lens\n[![ci](a.svg)](b)\n{_SAYS}\n", _SAYS, (3, 3)),
        (f"---\ntags: a tool that opens many images\n---\n{_SAYS}\n", _SAYS, (4, 4)),
        (f"{_SAYS}\n\n- [Install](#install)\n- [Use](#use)\n", _SAYS, (1, 1)),
        (f"{_SAYS}\n\n.. code-block:: sh\n\n   lens\n", _SAYS, (1, 1)),
        ("Lens opens images and is one of these:\n\n- fast\n", "Lens opens images and is one of these:\n\n- fast", (1, 3)),
        (_GENERIC, _GENERIC, (1, 1)),
        (f"Home page · User guide · Community chat · Release notes\n\n{_SAYS}\n", _SAYS, (3, 3)),
        (f"# Lens\n\n## Developer tooling\n\n{_SAYS}\n", _SAYS, (5, 5)),
        (f"# Lens\n\nEnglish | [Deutsch](README.de.md)\n\n## Intro\n{_SAYS}\n", _SAYS, (6, 6)),
        (f"<p>\n<img\n  src='a.png'\n  alt='The Lens window that shows an image'>\n</p>\n\n{_SAYS}\n", _SAYS, (7, 7)),
        (
            f"<details>\n<summary>Contents of this very long document</summary>\n\n<details>\n"
            f"</details>\n{_GENERIC}\n</details>\n\n{_SAYS}\n",
            _SAYS,
            (9, 9),
        ),
        (
            f"# Lens\n\n## Contents\n\n## Sponsors\n\n{_GENERIC}\n\n## News\n\n## About\n\n{_SAYS}\n",
            _SAYS,
            (13, 13),
        ),
        (f"<details>\nRun `lens`</details>\n\n{_SAYS}\n", _SAYS, (4, 4)),
        (f"{_SAYS} It strips `<ul>` and `<code>`.\n", f"{_SAYS} It strips `<ul>` and `<code>`.", (1, 1)),
        (f"# News Reader\n\n{_SAYS}\n", _SAYS, (3, 3)),
        ("Lens opens these many kinds of images:\n\n```\n1. small\n", "Lens opens these many kinds of images:", (1, 1)),
        (f"{_SAYS} It folds `<details>` and `</details>` too.\n", f"{_SAYS} It folds `<details>` and `</details>` too.", (1, 1)),
        (f"# Lens\n\n{_SAYS}\n***\n", _SAYS, (3, 3)),
        ("# Lens\n\nLens 是一个用于浏览本地图片的工具。\n", "Lens 是一个用于浏览本地图片的工具。", (3, 3)),
        # A paragraph past the limit ends with its last whole sentence.
        (f"{_SAYS}\n" * 30, "\n".join([_SAYS] * 13), (1, 13)),
        (f"# Build tools\n\n{_SAYS}\n\n```sh\nlens a.png\n```\n\nMore.\n", _SAYS, (3, 3)),
    ],
)
def test_the_introduction_is_the_first_prose(readme: str, text: str, span: tuple[int, int]) -> None:
    found = introduction({"README.md": readme.encode(), "docs/a.md": b"# Other\n"})
    assert found is not None
    assert (found.text, (found.start, found.end)) == (text, span)


@pytest.mark.parametrize(
    "readme",
    [
        "",
        "## Installation\n\nRun the installer and wait until it has finished its work.\n",
        f"\ufeff# Installation\n\n{_SAYS}\n",
        "# Lens\n\n    lens open the first image that is in this folder\n",
        "# Lens\n",
        "# Lens\n\n## Install\n\nRun the installer and wait until it has finished its work.\n",
        "# Lens\n" + "\n" * 60 + _SAYS + "\n",
        "# Lens\n\n- opens images from the terminal, a folder or the network\n",
        "# Lens\n\n```\n" + _SAYS + "\n```\n",
        "Installation\n============\n\nRun the installer and wait until it has finished.\n",
        "# Lens\n\n" + "word " * 2000,
    ],
)
def test_a_readme_that_does_not_introduce_gives_nothing(readme: str) -> None:
    assert introduction({"README.md": readme.encode()}) is None


def test_a_title_underlined_with_tildes_opens_no_code_block() -> None:
    found = introduction({"README.rst": f"Lens\n~~~~\n\n```\n\n{_GENERIC}\n\n```\n{_SAYS}\n".encode()})
    assert found is not None
    assert (found.text, found.start) == (_SAYS, 9)


def test_the_body_of_a_directive_is_no_introduction() -> None:
    readme = f"Lens\n====\n\n.. code-block:: sh\n\n   {_GENERIC}\n\n{_SAYS}\n"
    found = introduction({"README.rst": readme.encode()})
    assert found is not None and found.text == _SAYS


def test_a_literal_block_ends_the_introduction() -> None:
    readme = f"{_SAYS} Try::\n\n   lens open the first image here\n\n{_SAYS}\n"
    found = introduction({"README.rst": readme.encode()})
    assert found is not None
    assert (found.text, found.end) == (f"{_SAYS} Try::", 1)


def test_no_readme_gives_nothing() -> None:
    assert introduction({"docs/README.md": _SAYS.encode()}) is None
    assert introduction({}) is None
