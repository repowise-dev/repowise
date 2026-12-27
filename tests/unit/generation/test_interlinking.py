"""Unit tests for the interlinking post-processor."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from repowise.core.generation.interlinking import (
    LinkIndex,
    attach_wiki_links_and_backlinks,
    resolve_wiki_links,
    stored_titles,
)
from repowise.core.generation.models import GeneratedPage
from repowise.core.generation.page_generator import PriorPage


def _make_page(
    page_type: str,
    target_path: str,
    content: str = "",
    *,
    title: str = "",
) -> GeneratedPage:
    return GeneratedPage(
        page_id=f"{page_type}:{target_path}",
        page_type=page_type,
        title=title or f"{page_type} {target_path}",
        content=content,
        source_hash="x",
        model_name="mock",
        provider_name="mock",
        input_tokens=0,
        output_tokens=0,
        cached_tokens=0,
        generation_level=0,
        target_path=target_path,
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )


def test_resolve_links_for_file_reference():
    """A backtick-wrapped file path resolves to that file's page_id."""
    pages = [
        _make_page(
            "file_page",
            "src/auth/service.py",
            content="See `src/auth/utils.py` for helper functions.",
        ),
        _make_page("file_page", "src/auth/utils.py", content="utility functions"),
    ]

    attach_wiki_links_and_backlinks(pages, parsed_files=None)

    service_links = pages[0].metadata["wiki_links"]
    assert any(link["target_page_id"] == "file_page:src/auth/utils.py" for link in service_links)

    utils_backlinks = pages[1].metadata["backlinks"]
    assert any(bl["source_page_id"] == "file_page:src/auth/service.py" for bl in utils_backlinks)


def test_dedup_same_target_referenced_multiple_times():
    """Multiple mentions of one target collapse to one link."""
    pages = [
        _make_page(
            "file_page",
            "a.py",
            content="`b.py` does X. Earlier we noted `b.py` and then `b.py`.",
        ),
        _make_page("file_page", "b.py", content=""),
    ]

    attach_wiki_links_and_backlinks(pages)

    assert len(pages[0].metadata["wiki_links"]) == 1


def test_self_reference_excluded():
    """A page referencing itself does not create a self-link."""
    pages = [
        _make_page(
            "file_page",
            "a.py",
            content="This file `a.py` documents itself.",
        ),
    ]

    attach_wiki_links_and_backlinks(pages)

    assert pages[0].metadata["wiki_links"] == []


def test_unresolved_refs_are_dropped_silently():
    """Refs that point to non-existent pages produce no metadata noise."""
    pages = [
        _make_page(
            "file_page",
            "a.py",
            content="See `does/not/exist.py` for context.",
        ),
    ]

    attach_wiki_links_and_backlinks(pages)

    assert pages[0].metadata["wiki_links"] == []
    assert pages[0].metadata["backlinks"] == []


def test_index_resolves_basename_when_unique():
    """`utils.py` alone resolves if there's exactly one matching page."""
    pages = [
        _make_page("file_page", "src/lib/utils.py", content=""),
        _make_page("file_page", "src/app/main.py", content="Calls into `utils.py`."),
    ]

    attach_wiki_links_and_backlinks(pages)

    main_links = pages[1].metadata["wiki_links"]
    assert any(link["target_page_id"] == "file_page:src/lib/utils.py" for link in main_links)


def test_prior_page_ids_widen_forward_resolution():
    """On an incremental update, refs to pages outside the run's subset
    resolve via the persisted prior ids; backlinks stay run-local."""
    pages = [
        _make_page(
            "file_page",
            "src/app/main.py",
            content="Delegates to `src/lib/utils.py` in `src/lib` and reuses `helpers.py`.",
        ),
    ]

    attach_wiki_links_and_backlinks(
        pages,
        prior_page_ids=[
            "file_page:src/lib/utils.py",
            "file_page:src/lib/helpers.py",
            "module_page:src/lib",
            "flow_page:src/lib",  # not path-shaped, ignored
        ],
    )

    targets = {link["target_page_id"] for link in pages[0].metadata["wiki_links"]}
    assert targets == {
        "file_page:src/lib/utils.py",
        "file_page:src/lib/helpers.py",
        "module_page:src/lib",
    }


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (["repo_overview:shop"], "repo_overview:shop"),
        # As in a full index, a module of that name wins, in whatever order they are stored.
        (["repo_overview:shop", "module_page:shop"], "module_page:shop"),
        (["module_page:shop", "repo_overview:shop"], "module_page:shop"),
    ],
)
def test_the_repository_name_links_to_the_stored_overview(stored, expected):
    page = _make_page("file_page", "run.sh", "Starts `shop`.")

    attach_wiki_links_and_backlinks([page], prior_page_ids=stored)

    assert [link["target_page_id"] for link in page.metadata["wiki_links"]] == [expected]


def test_current_run_pages_win_over_prior_ids():
    """A page regenerated this run resolves to itself, not a stale prior id."""
    pages = [
        _make_page("file_page", "a.py", content="Uses `b.py`."),
        _make_page("file_page", "b.py", content=""),
    ]

    attach_wiki_links_and_backlinks(pages, prior_page_ids=["file_page:b.py"])

    assert pages[0].metadata["wiki_links"] == [
        {"anchor": "b.py", "target_page_id": "file_page:b.py", "kind": "file"}
    ]
    # b.py is in the run, so its backlink from a.py is materialized.
    assert pages[1].metadata["backlinks"][0]["source_page_id"] == "file_page:a.py"


def test_link_index_build_returns_expected_keys():
    pages = [
        _make_page("file_page", "src/x.py"),
        _make_page("module_page", "community-3"),
    ]
    idx = LinkIndex.build(pages, parsed_files=None)
    assert idx.by_path["src/x.py"] == "file_page:src/x.py"
    assert idx.by_target["community-3"] == "module_page:community-3"
    assert idx.resolve("x.py") == "file_page:src/x.py"


def test_backlinks_deterministic_ordering_above_cap():
    """Two runs with the same pages in different input orders produce
    identical backlinks lists (same order and same 25 elements kept)."""

    def _create_pages():
        hub = _make_page("file_page", "hub.py", content="")
        sources = [
            _make_page(
                "file_page",
                f"src/mod_{i:02d}.py",
                content="Calls into `hub.py` for setup.",
            )
            for i in range(30)
        ]
        return hub, sources

    hub1, sources1 = _create_pages()
    pages1 = [hub1, *sources1]
    attach_wiki_links_and_backlinks(pages1)

    hub2, sources2 = _create_pages()
    # Reverse the sources order for the second run
    pages2 = [hub2, *reversed(sources2)]
    attach_wiki_links_and_backlinks(pages2)

    assert len(hub1.metadata["backlinks"]) == 25
    assert len(hub2.metadata["backlinks"]) == 25
    assert hub1.metadata["backlinks"] == hub2.metadata["backlinks"]
    # Verify the kept entries are the first 25 alphabetically
    expected_ids = [f"file_page:src/mod_{i:02d}.py" for i in range(25)]
    actual_ids = [b["source_page_id"] for b in hub1.metadata["backlinks"]]
    assert actual_ids == expected_ids


def test_backlinks_deterministic_ordering_below_cap():
    """Fewer than 25 sources still sort deterministically across different input orders."""

    def _create_pages():
        hub = _make_page("file_page", "hub.py", content="")
        sources = [
            _make_page(
                "file_page",
                f"src/mod_{i:02d}.py",
                content="Calls into `hub.py` for setup.",
            )
            for i in (5, 2, 8, 1, 9)
        ]
        return hub, sources

    hub1, sources1 = _create_pages()
    attach_wiki_links_and_backlinks([hub1, *sources1])

    hub2, sources2 = _create_pages()
    attach_wiki_links_and_backlinks([hub2, *reversed(sources2)])

    assert hub1.metadata["backlinks"] == hub2.metadata["backlinks"]
    actual_ids = [b["source_page_id"] for b in hub1.metadata["backlinks"]]
    assert actual_ids == [
        "file_page:src/mod_01.py",
        "file_page:src/mod_02.py",
        "file_page:src/mod_05.py",
        "file_page:src/mod_08.py",
        "file_page:src/mod_09.py",
    ]


SHARED = [
    _make_page("file_page", path)
    for path in ("src/a/index.ts", "src/b/index.ts", "src/b/utils.ts", "lib/utils.ts")
]


def _parsed(path: str, *names: str) -> SimpleNamespace:
    symbols = [SimpleNamespace(name=n, qualified_name=n) for n in names]
    return SimpleNamespace(file_info=SimpleNamespace(path=path), symbols=symbols)


@pytest.mark.parametrize(
    ("page_path", "ref", "expected"),
    [
        ("src/b/index.ts", "index.ts", "src/b/index.ts"),
        ("src/b/index.ts::render", "index.ts", "src/b/index.ts"),
        ("src/a", "index.ts", "src/a/index.ts"),
        ("src/b/index.ts", "utils.ts", "src/b/utils.ts"),
        ("src/a/index.ts", "utils.ts", None),
    ],
    ids=["own file", "a symbol's file", "in the module", "beside the file", "nowhere near"],
)
def test_a_shared_file_name_means_the_near_file_or_none(page_path, ref, expected):
    for pages in (SHARED, SHARED[::-1]):
        page_id = LinkIndex.build(pages).resolve(ref, page_path)
        assert page_id == (f"file_page:{expected}" if expected else None)


def test_a_shared_symbol_name_means_the_pages_own_file_or_none():
    files = [_parsed("src/a/index.ts", "A.build", "only"), _parsed("src/b/index.ts", "build")]
    index = LinkIndex.build(SHARED, files)
    assert index.resolve("build", "src/b/index.ts") == "file_page:src/b/index.ts"
    assert index.resolve("build", "lib/utils.ts") is None
    assert index.resolve("A.build", "lib/utils.ts") == "file_page:src/a/index.ts"
    assert index.resolve("only", "lib/utils.ts") == "file_page:src/a/index.ts"


@pytest.mark.parametrize("name", ["get_context", "fileHref", "MAX_LINKS"])
def test_a_code_name_shared_with_a_test_means_the_production_file(name):
    files = [_parsed("tests/test_index.ts", name), _parsed("src/a/index.ts", name)]
    for order in (files, files[::-1]):
        index = LinkIndex.build(SHARED, order)
        assert index.resolve(name, "lib/utils.ts") == "file_page:src/a/index.ts"


@pytest.mark.parametrize(
    ("name", "other"),
    [("table", "tests/test_index.ts"), ("get_context", "src/b/index.ts")],
    ids=["a plain word", "two production files"],
)
def test_a_name_without_one_clear_owner_gets_no_link(name, other):
    index = LinkIndex.build(SHARED, [_parsed("src/a/index.ts", name), _parsed(other, name)])
    assert index.resolve(name, "lib/utils.ts") is None


def test_a_file_without_a_page_still_makes_its_name_shared():
    index = LinkIndex.build([_make_page("file_page", "src/a/setup.py")], [_parsed("lib/setup.py")])
    assert index.resolve("setup.py", "docs/guide.md") is None


def test_an_update_sees_names_shared_with_files_outside_the_run():
    index = LinkIndex.build([_make_page("file_page", "src/a/index.ts")])
    index.add_prior_page_ids(["file_page:src/b/index.ts"])
    assert index.resolve("index.ts", "docs/guide.md") is None


def test_a_page_of_a_file_that_is_gone_does_not_make_a_live_name_ambiguous():
    live = SimpleNamespace(file_info=SimpleNamespace(path="src/new/index.ts"), symbols=[])
    index = LinkIndex.build([_make_page("file_page", "src/new/index.ts")], [live])
    index.add_prior_page_ids(["file_page:src/old/index.ts"])
    assert index.resolve("index.ts", "docs/guide.md") == "file_page:src/new/index.ts"


def test_a_link_to_a_document_opens_its_first_section():
    sections = [_make_page("document_section", "docs/guide.md") for _ in range(3)]
    for n, page in enumerate(sections):
        page.page_id += f"#part-{n}"
    index = LinkIndex.build(sections)
    for ref in ("guide.md", "docs/guide.md"):
        assert index.resolve(ref, "src/a.py") == "document_section:docs/guide.md#part-0"


# -- names of pages, written in bold -------------------------------------------


def _flow(path: str = "cli.py::init", title: str = "How app init works") -> GeneratedPage:
    return _make_page("flow_page", path, title=title)


def _links(page: GeneratedPage) -> list[tuple[str, str, str]]:
    return [(w["anchor"], w["target_page_id"], w["kind"]) for w in page.metadata["wiki_links"]]


def test_a_bold_page_title_links_to_that_page_and_back():
    flow = _flow(title="How `app init` works")
    flow.title = "How app init works"
    home = _make_page(
        "onboarding", "onboarding/how_it_works", "Full: **How `app init` works**. **Bold**."
    )
    attach_wiki_links_and_backlinks([home, flow])
    assert _links(home) == [("How app init works", flow.page_id, "page")]
    assert [b["source_page_id"] for b in flow.metadata["backlinks"]] == [home.page_id]


def test_stars_in_code_do_not_hide_the_bold_name_after_them():
    flow = _flow(title="How a request to /files/*path is handled")
    text = "Pass `**kwargs` and `src/**` to **How a request to `/files/*path` is handled**."
    home = _make_page("onboarding", "onboarding/how_it_works", text)
    attach_wiki_links_and_backlinks([home, flow])
    assert _links(home) == [(flow.title, flow.page_id, "page")]


def test_a_page_named_and_referenced_as_code_gets_a_link_for_each():
    module = _make_page("module_page", "src/api", title="Public API")
    home = _make_page("onboarding", "onboarding/how_it_works", "**Public API** is in `src/api`.")
    attach_wiki_links_and_backlinks([home, module])
    assert _links(home) == [
        ("Public API", module.page_id, "page"),
        ("src/api", module.page_id, "file"),
    ]
    assert len(module.metadata["backlinks"]) == 1


def test_page_names_take_no_code_reference_out_of_the_cap():
    flow = _flow()
    files = [_make_page("file_page", f"src/f{i}.py") for i in range(3)]
    text = f"**{flow.title}** " + " ".join(f"`{f.target_path}`" for f in files)
    home = _make_page("onboarding", "onboarding/how_it_works", text)
    links = resolve_wiki_links(home, LinkIndex.build([home, flow, *files]), max_links_per_page=2)
    assert [link.kind for link in links] == ["page", "file", "file"]


def test_bold_words_that_are_not_names_of_wiki_pages_get_no_link():
    doc = _make_page("document_section", "README.md", "**Core** does the work.", title="Privacy")
    core = _make_page("module_page", "core", "**Privacy** matters. **Twin**.", title="Core")
    twins = [_make_page("module_page", path, title="Twin") for path in ("a", "b")]
    attach_wiki_links_and_backlinks([doc, core, *twins])
    assert _links(doc) == []  # the repository's own prose
    assert _links(core) == []  # a document heading, and a name two pages share


def test_an_update_links_the_names_of_pages_it_did_not_write():
    home = _make_page(
        "onboarding", "onboarding/how_it_works", "**How app init works**, **Core**, **Kernel**"
    )
    core = _make_page("module_page", "src/core", title="Core")
    stored = {
        "flow_page:cli.py::init": "How app init works",
        # The page whose name this run gave to another one, and that one's old name.
        "module_page:core": "Core",
        "module_page:src/core": "Kernel",
    }
    attach_wiki_links_and_backlinks([home, core], prior_titles=stored)
    assert _links(home) == [
        ("How app init works", "flow_page:cli.py::init", "page"),
        ("Core", core.page_id, "page"),
    ]


def test_a_removed_page_is_not_linked_to():
    def stored(title: str, status: str) -> PriorPage:
        return PriorPage("h", "m", "", title=title, freshness_status=status)

    prior = {
        "flow_page:a.py::gone": stored("How gone works", "tombstone"),
        "file_page:src/gone.py": stored("File: src/gone.py", "tombstone"),
        "file_page:src/kept.py": stored("File: src/kept.py", "stale"),
    }
    home = _make_page(
        "onboarding", "onboarding/how_it_works", "**How gone works** `src/gone.py` `src/kept.py`"
    )
    live = stored_titles(prior)
    attach_wiki_links_and_backlinks([home], prior_page_ids=live, prior_titles=live)
    assert _links(home) == [("src/kept.py", "file_page:src/kept.py", "file")]
