"""``REPOWISE_WEB_BUNDLE`` folder URLs keep the tarball in the path, not the query (#7432)."""

from __future__ import annotations

import pytest

from repowise.cli.commands.serve_cmd import _web_assets


@pytest.mark.parametrize(
    ("override", "expected"),
    [
        ("https://mirror.example/web", "https://mirror.example/web/repowise-web.tar.gz"),
        ("https://mirror.example/web/", "https://mirror.example/web/repowise-web.tar.gz"),
        (
            "https://mirror.example/web?ref=main",
            "https://mirror.example/web/repowise-web.tar.gz?ref=main",
        ),
        (
            "https://mirror.example/web/?ref=main#frag",
            "https://mirror.example/web/repowise-web.tar.gz?ref=main#frag",
        ),
        (
            "https://mirror.example/web.tar.gz?ref=main",
            "https://mirror.example/web.tar.gz?ref=main",
        ),
    ],
)
def test_web_bundle_source_folder_urls(
    monkeypatch: pytest.MonkeyPatch, override: str, expected: str
) -> None:
    monkeypatch.setenv(_web_assets.WEB_BUNDLE_ENV, override)
    assert _web_assets.web_bundle_source("0.64.1") == expected
