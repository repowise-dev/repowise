"""What the overview without a model quotes as the project's own introduction."""

from __future__ import annotations

import pytest

from repowise.core.generation.onboarding.docs import introduction

_SAYS = "Lens is a small viewer that opens images from the terminal."


@pytest.mark.parametrize(
    ("readme", "text", "span"),
    [
        (f"# Lens\n\n[![ci](a.svg)](b)\n[![x]][y]\n\n{_SAYS}\n", _SAYS, (6, 6)),
        (f"Lens\n====\n{_SAYS}\n\nIt is fast.\n", f"{_SAYS}\n\nIt is fast.", (3, 5)),
        (f"# Lens\n\n> Try the cloud, it needs no server at all today.\n\n{_SAYS}\n\n## Use\n", _SAYS, (5, 5)),
        (f"<h1>Lens</h1>\n<p>\n  <i>{_SAYS}</i>\n  <a href='x'>Join us</a>\n</p>\n", _SAYS, (1, 5)),
        (f"# Lens\n\nEnglish | [Deutsch](README.de.md)\n\n## Intro\n{_SAYS}\n", _SAYS, (6, 6)),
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
        "# Lens\n",
        "# Lens\n\n## Install\n\nRun the installer and wait until it has finished its work.\n",
        "# Lens\n" + "\n" * 60 + _SAYS + "\n",
        "# Lens\n\n- opens images from the terminal, a folder or the network\n",
        "# Lens\n\n```\n" + _SAYS + "\n```\n",
    ],
)
def test_a_readme_that_does_not_introduce_gives_nothing(readme: str) -> None:
    assert introduction({"README.md": readme.encode()}) is None


def test_no_readme_gives_nothing() -> None:
    assert introduction({"docs/README.md": _SAYS.encode()}) is None
    assert introduction({}) is None
