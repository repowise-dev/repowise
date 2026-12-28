"""Links and heading ids read the way the tool publishing the document reads them."""

from __future__ import annotations

import pytest

from repowise.core.analysis.doc_drift.extractor import extract
from repowise.core.analysis.doc_drift.models import DriftKind, DriftVerdict
from repowise.core.analysis.doc_drift.renderer import (
    DOCSIFY,
    GITHUB,
    MINTLIFY,
    SPHINX,
    RendererMap,
    docsify_slug,
    sphinx_slug,
)
from repowise.core.analysis.doc_drift.resolver import RepoIndex, resolve

RESOLVED, MISSING = DriftVerdict.RESOLVED, DriftVerdict.MISSING
UNCHECKABLE = DriftVerdict.UNCHECKABLE


def _resolve(link: str, doc: str, tree: set[str], docs: dict[str, str] | None = None, **kw):
    """The verdict on the last reference *link* makes: its target, not its anchor, when both."""
    index = RepoIndex.build(frozenset(tree | {doc}), docs or {}, **kw)
    return resolve(index, extract(f"[x]({link})", doc)[-1])


# -- detection ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("tree", "doc", "expected"),
    [
        ({"docs/index.html", "docs/zh/_sidebar.md"}, "docs/zh/a.md", ("docs/", DOCSIFY)),
        ({"docs/zh/_sidebar.md"}, "docs/zh/a.md", ("", GITHUB)),
        ({"docs/source/conf.py", "docs/source/index.rst"}, "docs/source/a.md", ("docs/source/", SPHINX)),
        ({"app/conf.py"}, "app/a.md", ("", GITHUB)),
        ({"docs/docs.json", "docs/index.mdx"}, "docs/a.mdx", ("docs/", MINTLIFY)),
        ({"docs/docs.json", "docs/index.md"}, "docs/a.md", ("", GITHUB)),
    ],
)
def test_a_tool_is_named_only_by_its_own_evidence(tree, doc, expected):
    assert RendererMap.detect(tree).zone(doc) == expected


def test_sphinx_is_found_when_the_index_does_not_hold_rst_files():
    """``.rst`` may or may not be an indexed language; the working tree answers either way."""
    tree = {"docs/conf.py", "docs/a.md"}
    assert RendererMap.detect(tree).zone("docs/a.md")[1] == GITHUB
    on_disk = {"docs/index.rst"}.__contains__
    assert RendererMap.detect(tree, on_disk).zone("docs/a.md")[1] == SPHINX


# -- link roots --------------------------------------------------------------

_DOCSIFY = {"docs/index.html", "docs/zh/_sidebar.md", "docs/zh/client/x.md"}


def test_docsify_reads_a_link_from_the_site_root():
    res = _resolve("zh/client/x.md", "docs/zh/_sidebar.md", _DOCSIFY)
    assert (res.verdict, res.resolved_target) == (RESOLVED, "docs/zh/client/x.md")
    assert _resolve("zh/client/gone.md", "docs/zh/_sidebar.md", _DOCSIFY).verdict is MISSING


def test_docusaurus_reads_a_link_from_its_content_folder_and_site_root():
    tree = {"docs/docusaurus.config.js", "docs/docs/cli/usage.md"}
    for link in ("cli/usage.md", "/cli/usage.md", "docs/cli/usage.md"):
        res = _resolve(link, "docs/docs/ui/inbox.md", tree)
        assert (res.verdict, res.resolved_target) == (RESOLVED, "docs/docs/cli/usage.md"), link
    assert _resolve("cli/gone.md", "docs/docs/ui/inbox.md", tree).verdict is MISSING


def test_without_the_tool_the_same_link_is_broken():
    assert _resolve("zh/client/x.md", "docs/zh/a.md", {"docs/zh/client/x.md"}).verdict is MISSING


# -- published pages ---------------------------------------------------------

_SPHINX = {
    "docs/conf.py",
    "docs/index.rst",
    "docs/setup.md",
    "docs/ref/api.rst",
    "docs/_templates/layout.html",
}


def test_an_html_link_needs_its_source_page():
    assert _resolve("setup.html", "docs/a.md", _SPHINX).resolved_target == "docs/setup.md"
    assert _resolve("ref/api.html", "docs/a.md", _SPHINX).resolved_target == "docs/ref/api.rst"
    assert _resolve("gone.html", "docs/a.md", _SPHINX).verdict is MISSING
    jekyll = {"docs/_config.yml", "docs/setup.md"}
    assert _resolve("setup.html", "docs/a.md", jekyll).verdict is RESOLVED
    # GitHub serves no such page.
    assert _resolve("setup.html", "docs/a.md", {"docs/setup.md", "x.html"}).verdict is MISSING


def test_an_rst_source_outside_the_index_is_uncheckable_not_missing():
    tree = {"docs/conf.py", "docs/index.md", "docs/page.html"}
    res = _resolve("api.html", "docs/a.md", tree, on_disk={"docs/api.rst"}.__contains__)
    assert res.verdict is UNCHECKABLE


def test_an_anchor_follows_the_html_link_to_its_source():
    docs = {"docs/setup.md": "## Host a challenge\n"}
    index = RepoIndex.build(frozenset(_SPHINX | {"docs/a.md"}), docs)
    good, bad = (
        next(r for r in extract(f"[x](setup.html#{frag})", "docs/a.md") if r.kind is DriftKind.ANCHOR)
        for frag in ("host-a-challenge", "gone")
    )
    assert resolve(index, good).verdict is RESOLVED
    assert resolve(index, bad).verdict is MISSING


# -- heading ids -------------------------------------------------------------


@pytest.mark.parametrize(
    ("heading", "slug"),
    [
        ("1.2.4.1 Environment", "_1241-environment"),
        ("3.2.1 eureka.service.url - Eureka service url", "_321-eurekaserviceurl-eureka-service-url"),
        ("2.2.1 Get the `installation` package", "_221-get-the-installation-package"),
        ("一、普通应用接入指南", "一、普通应用接入指南"),
    ],
)
def test_docsify_slug(heading, slug):
    assert docsify_slug(heading) == slug


@pytest.mark.parametrize(
    ("heading", "slug"),
    [
        ("Setup & Installation", "setup-installation"),
        ("Common Node/NPM Frontend Issues", "common-node-npm-frontend-issues"),
        ("2. Café setup", "cafe-setup"),
    ],
)
def test_sphinx_slug(heading, slug):
    assert sphinx_slug(heading) == slug


@pytest.mark.parametrize(
    ("tree", "text", "verdict"),
    [
        (_DOCSIFY, "## 1.2 Setup\n\n[x](#_12-setup)", RESOLVED),
        (_DOCSIFY, "## 1.2 Setup\n\n[x](#12-setup)", RESOLVED),
        (_DOCSIFY, "## 1.2 Setup\n\n[x](#_13-setup)", MISSING),
        (_SPHINX, "## Setup & use\n\n[x](#setup-use)", RESOLVED),
        (_SPHINX, "## Setup & use\n\n[x](#setup-run)", MISSING),
        (set(), "## Setup & use\n\n[x](#setup-use)", MISSING),
        # Mintlify's ids are its own: never guessed.
        ({"docs/docs.json", "docs/b.mdx"}, "## tasks.trigger()\n\n[x](#tasks-trigger)", UNCHECKABLE),
        # A browser decodes the fragment before matching it.
        (set(), "## 创建项目\n\n[x](#%E5%88%9B%E5%BB%BA%E9%A1%B9%E7%9B%AE)", RESOLVED),
    ],
)
def test_heading_anchors(tree, text, verdict):
    doc = "docs/a.md"
    index = RepoIndex.build(frozenset(tree | {doc}), {doc: text})
    assert resolve(index, extract(text, doc)[0]).verdict is verdict


def test_a_scheme_link_is_not_a_path():
    assert extract("[logo](pathname:///docs/logo.svg)", "docs/a.md") == []
