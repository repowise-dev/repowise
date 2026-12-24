"""What a front page cites and names is part of what its prompt gave it."""

from __future__ import annotations

import pytest

from repowise.core.generation.context.evidence import EvidenceItem
from repowise.core.generation.page_generator.written_check import check_written

PROMPT = """#### How `lens open` shows a file
It reads `src/open.py:10-20`, then `src/open.py:40-60`.
From `README.md:1-30`:
- `open`: Open a file. `src/cli.py:7`
### Top-level parts
- **Rendering** (`src/render`): draws. `src/render/draw.py`
"""


def _check(content: str, titles: tuple[str, ...] = ()) -> str:
    evidence = [
        EvidenceItem("pyproject.toml", "[project]\nname = 'lens'\n", False),
        EvidenceItem("src/app.py", "def main(): ...", False, "main", 5, 9),
    ]
    return check_written(content, PROMPT, evidence, titles)


@pytest.mark.parametrize(
    ("written", "kept"),
    [
        ("Reads it. `src/open.py:12-18`", "Reads it. `src/open.py:12-18`"),
        ("Declared. `src/cli.py:7`", "Declared. `src/cli.py:7`"),
        ("Whole file. `pyproject.toml:2`", "Whole file. `pyproject.toml:2`"),
        ("Main. `src/app.py:6-8`", "Main. `src/app.py:6-8`"),
        # Runs past the span: the span itself.
        ("Reads it. `src/open.py:12-25`", "Reads it. `src/open.py:10-20`"),
        # Between two spans, or past the end: the file without the lines.
        ("Reads it. `src/open.py:25-30`", "Reads it. `src/open.py`"),
        ("Reads it. `README.md:90-99`", "Reads it. `README.md`"),
        ("Draws (`src/render/draw.py:3-4`).", "Draws (`src/render/draw.py`)."),
        # A file the prompt never showed: only the sentence stays.
        ("Stores it. `src/store.py:3-4`", "Stores it."),
        ("Stores it (`src/store.py:3-4`).", "Stores it."),
        # An address is no citation.
        ("Open `127.0.0.1:8080` or `lens.dev:443`.", "Open `127.0.0.1:8080` or `lens.dev:443`."),
    ],
)
def test_a_citation_stays_inside_what_the_prompt_showed(written: str, kept: str) -> None:
    assert _check(written) == kept


def test_a_page_that_is_not_there_is_not_named() -> None:
    page = (
        "# How It Works\n\n## Open\n\n- **Fast**: a term, not a page.\n\n"
        "It opens. Full walkthrough: **How `lens open` shows a file**.\n\n"
        "## Close\n\nIt closes. Full walkthrough: **How `lens close` ends**.\n\n"
        "## Where to read next\n\n- **Rendering** draws.\n- **Saving** saves.\n"
        "- **Storage** stores.\n- **`src/x.py`** is a file.\n"
    )
    assert _check(page, ("Storage",)) == page.replace(
        " Full walkthrough: **How `lens close` ends**.", ""
    ).replace("- **Saving** saves.\n", "")


def test_a_reading_list_with_no_page_left_goes_with_its_heading() -> None:
    page = "## Open\n\nIt opens.\n\n## Where to read next\n\n- **Saving** saves.\n"
    assert _check(page) == "## Open\n\nIt opens.\n\n"


def test_an_empty_code_block_is_left_out() -> None:
    page = "Install:\n\n```bash\n```\n\nRun:\n\n```bash\nlens open\n```\n"
    assert _check(page) == "Install:\n\n\nRun:\n\n```bash\nlens open\n```\n"
