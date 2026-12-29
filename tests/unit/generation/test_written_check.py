"""What a front page cites and names is part of what its prompt gave it."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from repowise.core.generation.context.evidence import EvidenceItem
from repowise.core.generation.page_generator.orchestrate import _GenerationRun
from repowise.core.generation.page_generator.written_check import check_written

PROMPT = """#### How `lens open` shows a file
It reads `src/open.py:10-20`, then `src/open.py:40-60`.
From `README.md:1-30`:
From `docs/a.md:1-20`:
From `docs/a.md:21-40`:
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
        # As part of a sentence it stays as words.
        ("The entry is `src/a.py:3-4`, which starts.", "The entry is src/a.py, which starts."),
        ("- `src/a.py:3-4` - the CLI", "- src/a.py - the CLI"),
        ("Reads (`src/a.py:3`, `src/cli.py:7`).", "Reads (src/a.py, `src/cli.py:7`)."),
        ("Reads it. `src/a.py:3` `src/b.py:4`", "Reads it."),
        # Two spans that touch, cited together.
        ("Both. `src/open.py:60-70`", "Both. `src/open.py:40-60`"),
        ("Both. `docs/a.md:5-35`", "Both. `docs/a.md:5-35`"),
        # Two lines were supplied, not three.
        ("Whole file. `pyproject.toml:3`", "Whole file. `pyproject.toml`"),
        ("Run it. `INSTALL.md:90-99`", "Run it."),
        # An address is no citation.
        ("Use `127.0.0.1:8080` or `node.js:18`.", "Use `127.0.0.1:8080` or `node.js:18`."),
    ],
)
def test_a_citation_stays_inside_what_the_prompt_showed(written: str, kept: str) -> None:
    assert _check(written) == kept


def test_a_page_that_is_not_there_is_not_named() -> None:
    page = (
        "# How It Works\n\n## Open\n\n- **Fast**: a term, not a page.\n\n"
        "It opens. Full walkthrough: **How `lens open` shows a file**.\n\n"
        "## Close\n\nIt closes. Full walkthrough: **How `lens close` ends**.\n\n"
        "## Where to read next\n\n- **Rendering** draws.\n- **Saving** saves.\n  And more.\n"
        "- **Storage:** stores.\n- **`src/x.py`** is a file.\n- **`./src/y.py`** is one too.\n"
    )
    page += "- **Rendering** again.\n"
    in_code = "- **`lens close`** closes.\n"
    assert _check(page + in_code, ("storage",)) == _check(page, ("storage",))
    assert _check(page, ("storage",)) == page.replace(
        " Full walkthrough: **How `lens close` ends**.", ""
    ).replace("- **Saving** saves.\n  And more.\n", "")


def test_a_list_of_terms_at_the_end_is_not_a_reading_list() -> None:
    page = "## Open\n\nIt opens.\n\n## Words you will meet\n\n- **Shard**: a slice.\n"
    assert _check(page) == page


def test_a_tip_that_shares_a_list_with_a_page_name_stays() -> None:
    page = (
        "## Troubles\n\n- **Rendering** is slow.\n- **Permission denied** means no rights.\n\n"
        "```md\n- **Rendering** draws.\n- **Rendering** has themes.\n```\n"
    )
    assert _check(page) == page


def test_an_empty_code_block_is_left_out() -> None:
    page = "Install:\n\n```bash\n```\n\nRun:\n\n```bash\nlens open\n```\n"
    assert _check(page) == "Install:\n\n\nRun:\n\n```bash\nlens open\n```\n"
    both = "```sh\nbuild\n```\n```python\nrun()\n```\n"
    assert _check(both) == both


def test_code_is_left_as_written() -> None:
    """A bad citation elsewhere on the page changes nothing inside a code block."""
    code = "```python\nt = (1,)\nf(\n    a,\n)\nfor (;;) {}  # `src/store.py:3-4`\n```\n"
    assert _check(f"Stores it. `src/store.py:3-4`\n\n{code}") == f"Stores it.\n\n{code}"


@pytest.mark.parametrize(
    "block",
    [
        "````md\n```bash\nls\n```\n````\n",
        "````md\n```\n```\n````\n",
        "~~~md\n```\n```\n~~~\n",
        "```sh\nls\n",
        # Never closed: the shorter fence is its text.
        "````md\n```\n",
        # An example of a page names pages that need not be there.
        "```md\n## Next\n\n- **Rendering** draws.\n- **Old** was.\nFull walkthrough: **Old**.\n```\n",
    ],
)
def test_a_block_that_shows_a_fence_is_one_block(block: str) -> None:
    assert _check(f"Before.\n\n{block}") == f"Before.\n\n{block}"


def test_a_reading_list_that_shows_commands_is_checked() -> None:
    def item(name: str, command: str) -> str:
        return f"- **{name}** tells how.\n  ```sh\n{command}  ```\n"

    kept = "## Next\n\n" + item("Parsing", "  npm ci\n") + item("Storage", "  npm test\n")
    titles = ("Parsing", "Storage")
    assert _check(kept + item("Old", "  npm start\n"), titles) == kept
    # The blank line ends the item within its block: taking it out would leave half a block.
    cut = kept + item("Old", "  npm start\n\n  npm stop\n")
    assert _check(cut, titles) == cut


def test_a_stored_page_this_run_removes_is_no_page_to_read() -> None:
    stored = {
        "flow_page:cli-open": ("How `lens open` works", "fresh"),
        "flow_page:cli-close": ("How `lens close` works", "fresh"),
        "module_page:src": ("Source", "fresh"),
        "flow_page:cli-find": ("How `lens find` works", "fresh"),
        "module_page:old": ("Old", "fresh"),
        "onboarding:onboarding/active_landscape": ("Project activity", "fresh"),
        "file_page:gone.py": ("Gone", "tombstone"),
    }
    prior = {
        page_id: SimpleNamespace(
            title=title,
            freshness_status=status,
            provider_name="template" if page_id == "flow_page:cli-close" else "openai",
        )
        for page_id, (title, status) in stored.items()
    }
    run = SimpleNamespace(
        gen=SimpleNamespace(_prior_pages=prior),
        flow_plans=lambda: [SimpleNamespace(page_id="flow_page:cli-open")],
        sel_module_groups=[SimpleNamespace(key="src")],
        only_page_ids=None,
    )
    kept = {"How `lens open` works", "Source", "Project activity"}
    assert set(_GenerationRun.kept_titles(run)) == kept
    # A run over some pages removes no page a model wrote.
    run.only_page_ids = {"repo_overview:r"}
    assert set(_GenerationRun.kept_titles(run)) == kept | {"Old", "How `lens find` works"}
