"""A ``.rst`` document quoted on a page shows no Sphinx markup and keeps its code and line count."""

from __future__ import annotations

import pytest

from repowise.core.generation.onboarding.docs import doc_sections
from repowise.core.generation.onboarding.introduction import introduction
from repowise.core.generation.prose import rest_document


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("See :doc:`/quickstart`.", "See `/quickstart`."),
        ("See :ref:`the setup <install-env>`.", "See the setup."),
        (":class:`~flask.Flask` and :pypi:`tox`", "`flask.Flask` and `tox`"),
        ("Use ``pip`` or :command:`brew`", "Use `pip` or `brew`"),
        ("a `guide <https://x.io/a>`_ here", "a [guide](https://x.io/a) here"),
        ("from `Homebrew`_ or `the docs`__", "from Homebrew or the docs"),
        (":file:`~/.pypirc`, :code:`git checkout <branch>`", "`~/.pypirc`, `git checkout <branch>`"),
        ("the ``first\nline`` wraps", "the `first\nline` wraps"),
        ("write ``:ref:`x <y>` `` so", "write ``:ref:`x <y>` `` so"),
        ("`emphasis` and snake_case_ stay", "`emphasis` and snake_case_ stay"),
    ],
)
def test_inline_markup(raw: str, shown: str) -> None:
    assert rest_document(raw) == shown


def test_code_blocks_stay_as_written() -> None:
    text = (
        "Run ``a``::\n\n    echo ``b`` `c`_\n\nThen ``d``.\n\n"
        ".. code-block:: sh\n   :caption: x\n\n   echo ``e``\n\n"
        "-   With ``f``::\n\n        echo ``g``\n\n    and ``h``.\n\n"
        ".. note::\n    Not ``i``.\n"
    )
    text += "\n>>> ``j``\n``k``\n\n- Tab::\n\n\t``l``\n\n- .. note::\n\n     Not ``m``.\n"
    out = rest_document(text)
    for kept in ("echo ``b`` `c`_", "echo ``e``", "echo ``g``", ">>> ``j``\n``k``\n", "\t``l``"):
        assert kept in out
    for changed in ("Run `a`::", "Then `d`.", "With `f`::", "and `h`.", "Not `i`.", "Not `m`."):
        assert changed in out


def test_a_title_over_two_lines_keeps_the_line_count() -> None:
    text = "see :doc:`the cryptography guide\n<cryptography:installation>`, or `their\nsite <https://x.io>`_."
    out = rest_document(text)
    assert out == "see the cryptography guide\n, or [their\nsite](https://x.io)."
    assert out.count("\n") == text.count("\n")


def test_documents_are_quoted_without_markup() -> None:
    guide = "Install ``cool``\n================\n\nRead :doc:`usage` first.\n"
    section = doc_sections({"docs/install.rst": guide.encode()})[0]
    assert (section.heading, section.start, section.end) == ("Install `cool`", 1, 4)
    assert "Read `usage` first." in section.text
    markdown = doc_sections({"docs/install.md": b"# Install\n\nWrite :doc:`usage` here.\n"})[0]
    assert ":doc:`usage`" in markdown.text


def test_the_introduction_shows_no_markup() -> None:
    readme = "Cool\n====\n\nCool is a client for the `Fast <https://fast.io>`_ service, built on :mod:`http`.\n"
    said = introduction({"README.rst": readme.encode()})
    assert said is not None
    assert said.text == "Cool is a client for the [Fast](https://fast.io) service, built on `http`."
