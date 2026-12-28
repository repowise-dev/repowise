"""An unreachable file is no stronger than what the graph could have seen.

From the 25 Nov hosted audit: an Elixir controller the router names
(``get "/health", HealthController, :check``), a PHP file reached by a computed
``require_once``, a C++ header five files include through an unresolved
``<rw_mingw.hpp>``, and a Rails service class untouched for years all came out
as almost surely dead. Each fixture is parsed by the real pipeline.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.analysis.dead_code.risk_factors import (
    DOUBT_CONFIDENCE,
    WEAK_DOUBT_CONFIDENCE,
    Doubt,
)
from repowise.core.pipeline.incremental import build_repo_graph

UNPROVEN_FILE_CONFIDENCE = DOUBT_CONFIDENCE[Doubt.WEAK_LANGUAGE]


def _confidences(root: Path, files: dict[str, str]) -> dict[str, float]:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _parsed, source_map, builder, _s, _c = build_repo_graph(
        root, [], collect_sources=True, read_only=True
    )
    graph = builder.graph()
    analyzer = DeadCodeAnalyzer(
        graph,
        parsed_files=builder._parsed_files,
        source_map=source_map,
        repo_root=root,
    )
    report = analyzer.analyze({"min_confidence": 0.0, "detect_zombie_packages": False})
    return {
        f.file_path: f.confidence
        for f in report.findings
        if f.kind is DeadCodeKind.UNREACHABLE_FILE
    }


def test_elixir_files_never_pass_the_weak_resolver_ceiling(tmp_path):
    found = _confidences(
        tmp_path,
        {
            "mix.exs": "defmodule App.MixProject do\n  use Mix.Project\nend\n",
            "lib/app_web/router.ex": (
                "defmodule AppWeb.Router do\n  use Phoenix.Router\n"
                '  scope "/", AppWeb do\n    get "/health", HealthController, :check\n  end\nend\n'
            ),
            "lib/app_web/controllers/health_controller.ex": (
                "defmodule AppWeb.HealthController do\n"
                "  def check(conn, _params), do: put_view(conn, html: AppWeb.ErrorHTML)\nend\n"
            ),
            "lib/app_web/controllers/error_html.ex": (
                "defmodule AppWeb.ErrorHTML do\n  def render(t, _a), do: t\nend\n"
            ),
            "lib/app/orphan_report.ex": (
                "defmodule App.OrphanReport do\n  def build(rows), do: Enum.count(rows)\nend\n"
            ),
        },
    )
    for path in (
        "lib/app_web/controllers/health_controller.ex",
        "lib/app_web/controllers/error_html.ex",
        "lib/app/orphan_report.ex",
    ):
        assert found[path] == pytest.approx(UNPROVEN_FILE_CONFIDENCE), path


def test_php_computed_includes_never_pass_the_ceiling(tmp_path):
    files = {
        "main.php": (
            "<?php\n$srcdir = __DIR__ . '/lib';\n"
            "require_once(\"$srcdir/interp.php\");\n"
            "require_once($GLOBALS['srcdir'] . '/glob.php');\n"
            "interp_fn(); glob_fn();\n"
        ),
        "lib/interp.php": "<?php\nfunction interp_fn() { return 1; }\n",
        "lib/glob.php": "<?php\nfunction glob_fn() { return 1; }\n",
        "lib/orphan_helper.php": "<?php\nfunction never_called_fn() { return 2; }\n",
    }
    found = _confidences(tmp_path, files)
    for path in ("lib/interp.php", "lib/glob.php", "lib/orphan_helper.php"):
        assert found[path] <= UNPROVEN_FILE_CONFIDENCE, path


def test_cpp_header_code_names_is_capped_and_one_only_a_doc_names_is_not(tmp_path):
    found = _confidences(
        tmp_path,
        {
            # A computed include names the header, but no resolver follows it.
            "src/main.cpp": (
                "#define COMPAT_HEADER <rw_mingw.hpp>\n#include COMPAT_HEADER\n"
                "int main() { return 0; }\n"
            ),
            "rwengine/compat/rw_mingw.hpp": (
                "#pragma once\n#ifdef __MINGW32__\n#define RW_MINGW_COMPAT 1\n#endif\n"
            ),
            "rwengine/legacy/orphan_math.hpp": "#pragma once\n#define ORPHAN_MATH_SCALE 3\n",
            # A doc writes a name without using it.
            "docs/notes.md": "orphan_math is kept for the old build.\n",
        },
    )
    assert found["rwengine/compat/rw_mingw.hpp"] == pytest.approx(
        DOUBT_CONFIDENCE[Doubt.FILE_NAMED]
    )
    assert found["rwengine/legacy/orphan_math.hpp"] == pytest.approx(WEAK_DOUBT_CONFIDENCE)


def test_rails_file_stays_below_the_list(tmp_path):
    found = _confidences(
        tmp_path,
        {
            "Gemfile": "source 'https://rubygems.org'\ngem 'rails'\n",
            "app/controllers/application_controller.rb": (
                "class ApplicationController < ActionController::Base\nend\n"
            ),
            "app/controllers/campaigns_controller.rb": (
                "class CampaignsController < ApplicationController\n"
                "  def create\n    CampaignConversationBuilder.new(params).perform\n  end\nend\n"
            ),
            "app/services/campaign_conversation_builder.rb": (
                "class CampaignConversationBuilder\n  def perform; end\nend\n"
            ),
            "app/models/legacy_ledger.rb": "class LegacyLedger < ApplicationRecord\nend\n",
        },
    )
    assert found, "the fixture produced no unreachable files"
    assert all(conf <= UNPROVEN_FILE_CONFIDENCE for conf in found.values()), found
