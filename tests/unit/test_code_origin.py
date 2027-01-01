"""One origin per file: production, test, vendored, docs_example, generated, tooling, build, data."""

from __future__ import annotations

import pytest

from repowise.core import copied_code
from repowise.core.code_origin import (
    CODE_ORIGINS,
    code_origin,
    is_build_file,
    is_generated_header,
    is_migration_path,
    is_vendored_or_generated_path,
    path_origin,
    ship_rank,
    unscored_origin,
)
from tests.unit._timing import assert_linear_growth

_JQUERY = (
    "/*!\n"
    " * jQuery JavaScript Library v3.6.0\n"
    " * https://jquery.com/\n"
    " * Copyright OpenJS Foundation and other contributors\n"
    " * Released under the MIT license\n"
    " */\n"
    "(function (global, factory) {\n"
)
_TYPEAHEAD = (
    "/*!\n"
    " * typeahead.js 0.10.5\n"
    " * https://github.com/twitter/typeahead.js\n"
    " * Copyright 2013-2014 Twitter, Inc. and other contributors; Licensed MIT\n"
    " */\n"
)
_OWN_HEADER = (
    "// Copyright (c) 2024 Acme Corp. All rights reserved.\n"
    "// Licensed under the MIT License.\n"
    "export function boot() {}\n"
)


@pytest.mark.parametrize("prefix", ["", "      * Copyright Acme\n\n\n"])
@pytest.mark.parametrize("as_bytes", [False, True])
def test_rocket_bms_copybook_is_generated_but_stays_indexed(prefix: str, as_bytes: bool) -> None:
    text = (
        prefix
        + "      *   Rocket Visual COBOL 2017  7.0.00247\n"
        + "      *   Rocket BMS Screen Painter\n"
        + "      *   MapSet Name   MBANK30\n"
        + "       01 MBANK30I.\n"
        + "          02 FIELDL PIC S9(4) COMP.\n"
    )
    assert code_origin("sources/copybook/MBANK30.cpy", text.encode() if as_bytes else text) == (
        "generated"
    )
    assert not is_generated_header(text)


@pytest.mark.parametrize(
    "text",
    [
        "      * Hand-written map fields\n       01 MBANK30I.\n",
        "      * Rocket Visual COBOL 2017 7.0.00247\n       01 MBANK30I.\n",
        "      * Workaround for Rocket BMS Screen Painter\n       01 MBANK30I.\n",
        "      * Rocket BMS Screen Painter compatibility\n       01 MBANK30I.\n",
        "       01 MBANK30I.\n      * Rocket BMS Screen Painter\n",
        "\n" * 40 + "      * Rocket BMS Screen Painter\n       01 MBANK30I.\n",
    ],
)
def test_hand_written_copybook_is_not_a_painter_output(text: str) -> None:
    assert code_origin("sources/copybook/MBANK30.cpy", text) == "production"
    assert not is_generated_header(text)


def test_rocket_bms_mention_outside_copybooks_stays_production() -> None:
    assert code_origin("src/painter.py", "# Rocket BMS Screen Painter\nprint('example')\n") == (
        "production"
    )


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/flask/app.py", "production"),
        ("app.py", "production"),
        ("src/examples.py", "production"),  # a file named for examples is code
        ("pkg/external_api/client.go", "production"),
        ("pkg/external/client.go", "production"),  # external/ only at the root
        ("tests/test_app.py", "test"),
        ("src/app.test.ts", "test"),
        # Storybook and Cypress material is test support, not production (#4613)
        ("src/Button.stories.tsx", "test"),
        (".storybook/preview.ts", "test"),
        ("cypress/support/commands.ts", "test"),
        ("cypress/fixtures/user.json", "test"),
        ("tests-build/src/lib.rs", "test"),
        ("tests-integration/src/lib.rs", "test"),
        ("tests-integration/tests/macros.rs", "test"),
        ("app/tests_results/service.py", "production"),
        ("lab/tests_catalog/models.py", "production"),
        ("src/tests-ui/app.ts", "production"),
        ("internal/tests_api/handler.go", "production"),
        (
            "packages/codemods/src/v5/remove-overloads/__testfixtures__/default-import.input.tsx",
            "test",
        ),
        ("__testfixtures__/default-import.output.tsx", "test"),
        ("src/transforms/__testfixtures__/nested/input.js", "test"),
        ("src\\transforms\\__testfixtures__\\input.js", "test"),
        ("src/testfixtures/transform.ts", "production"),
        ("src/__testfixtures__extra/transform.ts", "production"),
        ("src/transforms/__testfixtures__.ts", "production"),
        ("src/__fixtures__/input.ts", "test"),
        ("src/__mocks__/api.ts", "test"),
        ("src/__snapshots__/component.snap", "test"),
        ("src/fixtures/transform.ts", "production"),
        # a `tests/` folder inside a JS-family `src` tree is a product feature
        ("packages/web/src/app/repos/[id]/tests/page.tsx", "production"),
        ("packages/web/src/components/tests/tests-view.tsx", "production"),
        ("packages/web/src/components/tests/tests-view.test.tsx", "test"),
        ("vendor/github.com/x/y.go", "vendored"),
        ("web/node_modules/lodash/index.js", "vendored"),
        ("static/bower_components/jquery/jquery.js", "vendored"),
        ("third_party/zlib/inflate.c", "vendored"),
        ("src/thirdparty/docopt.py", "vendored"),
        ("external/abseil/str.cc", "vendored"),
        ("extlibs/headers/stb_image/stb_image.h", "vendored"),
        ("extlibs/headers/miniaudio/miniaudio.c", "vendored"),
        ("deps/ExtLibs/glad/include/glad/gl.h", "vendored"),
        ("src/extlib/parser.cpp", "production"),  # singular: not the convention
        ("extlibs/pathlib.go", "production"),  # a Go module's own package
        # cloned reference checkouts in a root .repos/ are someone else's code
        (".repos/foo/src/index.ts", "vendored"),
        (".repos/foo/packages/a/src/x.ts", "vendored"),
        ("src/repos/a.ts", "production"),
        ("packages/external/a.ts", "production"),
        ("static/js/app.min.js", "vendored"),
        ("assets/site.min.css", "vendored"),
        ("docs_src/tutorial/first_steps.py", "docs_example"),
        ("docs/conf.py", "docs_example"),
        ("doc/man_docs.go", "production"),  # cobra's doc/ is a shipped package
        ("src/x/examples/a.py", "docs_example"),
        ("pkg/samples/registry.go", "docs_example"),
        ("src/tutorials/steps.py", "production"),
        ("examples/a.py", "docs_example"),
        ("docs/examples/a.py", "docs_example"),
        # A product's own docs routes ship; only a root docs tree is docs.
        ("app/docs/page.tsx", "production"),
        ("src/pages/docs/[slug].tsx", "production"),
        ("pkg/docs_src/handler.py", "production"),
        ("examples/tutorial/app.py", "docs_example"),
        ("example/main.go", "docs_example"),
        ("samples/hello/Program.cs", "docs_example"),
        ("tutorials/part1/app.js", "docs_example"),
        ("tutorial_01/app.py", "docs_example"),
        ("sample-app/src/Main.kt", "docs_example"),
        ("sample-apps/demo/App.tsx", "docs_example"),
        ("test-app/src/Main.kt", "docs_example"),
        ("test_apps/openapi_test_app/main.py", "docs_example"),
        ("aeron-samples/src/main/java/io/aeron/samples/Ping.java", "docs_example"),
        ("modules/foo-examples/a.ts", "docs_example"),
        ("src/examples-api/a.ts", "production"),
        ("playground/a.py", "docs_example"),
        ("src/pkg/playground/a.py", "production"),
        ("scripts/release.py", "tooling"),
        (".github/scripts/label.js", "tooling"),
        # Skills, hooks and plugins installed for a coding agent.
        (".claude/skills/x/lib/a.js", "tooling"),
        (".claude/hooks/a.py", "tooling"),
        (".agents/skills/x/helper.py", "tooling"),
        (".codex/skills/x/helper.py", "tooling"),
        (".cursor/skills/x/a.js", "tooling"),
        (".gemini/hooks/a.js", "tooling"),
        (".kiro/skills/x/a.py", "tooling"),
        (".opencode/plugins/a.ts", "tooling"),
        (".windsurf/skills/x/a.py", "tooling"),
        (".claude/hooks/pre-commit", "tooling"),
        (".claude/skills/x/schema.sql", "tooling"),
        ("apps/web/.claude/skills/x/a.js", "tooling"),
        (".claude/hooks/tests/test_a.py", "test"),
        (".claude/skills/x/examples/a.py", "docs_example"),
        (".claude/skills/x/vendor/a.js", "vendored"),
        (".claude/skills/x/build/generated/a.ts", "generated"),
        # The source of a repository that publishes skills or plugins.
        ("skills/x/a.py", "production"),
        # The project's own prose in an agent folder.
        (".claude/skills/x/SKILL.md", "production"),
        (".kiro/specs/login/design.md", "production"),
        ("plugins/x/skills/y/a.py", "production"),
        ("src/agents/claude.py", "production"),
        # Browser scripts a served static tree ships are product code.
        ("src/main/resources/static/scripts/pages/OwnerDetailsPage.js", "production"),
        ("src/Shop.Web/wwwroot/Scripts/checkout.js", "production"),
        ("public/scripts/app.js", "production"),
        ("scripts/public/seed.py", "tooling"),
        ("tools/gen.go", "tooling"),
        ("eng/tools/gen.cs", "tooling"),
        ("hack/tools/main.go", "tooling"),
        ("ci/tools/lint.py", "tooling"),
        ("Tools/Gen/Program.cs", "tooling"),
        ("build/tools/gen.py", "tooling"),
        # ``build/`` and ``devtools/`` are tooling outside a ``src/`` tree only.
        ("build/build.ts", "tooling"),
        ("tools/build/release.py", "tooling"),
        ("scripts/build/bundle.js", "tooling"),
        ("packages/build/index.ts", "tooling"),
        ("build/cucumber-test-runner/src/com/x/Main.java", "tooling"),
        ("buildSrc/src/main/java/org/x/build/Conventions.java", "tooling"),
        ("devtools/cypress/support.js", "tooling"),
        ("packages/next/src/build/x.ts", "production"),
        ("src/node/build/build.ts", "production"),
        ("crates/turbopack-cli/src/build/mod.rs", "production"),
        ("lib/src/backends/build/analyzer.dart", "production"),
        ("src/main/java/org/apache/commons/io/build/AbstractOrigin.java", "production"),
        ("packages/react-devtools-shared/src/devtools/ContextMenu.js", "production"),
        ("drift/lib/src/runtime/devtools/devtools.dart", "production"),
        ("Src/Build/Compiler.cs", "production"),
        ("src/build/scripts/bundle.py", "tooling"),
        ("src/build/generated/x.ts", "generated"),
        # A package manager writes its lockfile; the manifest beside it is the project's.
        ("Cargo.lock", "generated"),
        ("services/api/go.sum", "generated"),
        ("web/package-lock.json", "generated"),
        ("Gemfile.lock", "generated"),
        ("go.mod", "production"),
        ("src/build/__tests__/a.ts", "test"),
        # A ``tools/`` folder inside the product is its own code.
        ("lib/ai/tools/get-weather.ts", "production"),
        ("src/tools/search.py", "production"),
        ("pkg/tools/client.go", "production"),
        ("src/main/java/com/x/tools/HttpUtil.java", "production"),
        ("modal_app/security/tools/gitleaks.py", "production"),
        ("libs/core/core_lib/tools/base.py", "production"),  # an agent's tools package
        ("agent/tools/search.sh", "production"),
        # A script under a capitalised ``Tools/`` at any depth is a developer's.
        ("Code/Tools/ShaderCompiler/Source/export_keywords.py", "tooling"),
        ("Plugins/Art/Interface/Tools/DCC/Blender/start.py", "tooling"),
        ("Engine/Tools/Deploy/run.bat", "tooling"),
        ("Code\\Tools\\Gen\\gen.py", "tooling"),
        ("Engine/Tools/tests/test_gen.py", "test"),
        ("public/Tools/install.sh", "production"),  # served to users
        ("Engine/tools/gen.py", "production"),
        ("Code/Tools/AssetProcessor/Native/main.cpp", "production"),  # a shipped program
        ("Source/Tools/Inspector.cs", "production"),
        # A root ``cmake/`` holds the build's helpers, whatever their language.
        ("cmake/Tools/Platform/Android/android_support.py", "tooling"),
        ("cmake/check_include_style.py", "tooling"),
        ("CMake/install_test_project/test.sh", "tooling"),
        ("cmake/detect_libcpp_version.cpp", "tooling"),
        ("cmake/FindFoo.cmake", "build"),
        ("internal/grammars/cmake/parser.c", "production"),  # a CMake grammar
        ("src/cmake/__init__.py", "production"),
        # Dart's ``tool/`` (flutter samples' CI scripts), but not a shipped one.
        ("tool/ci_script.dart", "tooling"),
        ("desktop_photo_search/material/tool/grind.dart", "tooling"),
        ("lib/src/tool/picker.dart", "production"),
        ("lib/tool/picker.dart", "production"),
        ("bin/tool/run.dart", "production"),
        ("packages/app/lib/tool/picker.dart", "production"),
        ("src/cmd/go/internal/tool/tool.go", "production"),
        ("tool/release.py", "production"),
        ("benchmarks/bench_app.py", "tooling"),
        ("benchmark/run.py", "tooling"),
        ("include/benchmark/benchmark.h", "production"),
        ("app/migrations/0001_initial.py", "tooling"),
        ("db/alembic/versions/abc_add.py", "tooling"),
        ("setup.py", "build"),
        ("vite.config.ts", "build"),
        ("fabfile.py", "tooling"),
        ("eslint.config.mjs", "tooling"),
        ("db/migrate/20240101_add_users.rb", "tooling"),
        ("db/data_migrations/20240101_backfill.rb", "tooling"),
        ("src/django_test_migrations/logic.py", "production"),
        # A singular migration/ directory counts when its entries are numbered.
        ("packages/database/migration/20240101_add_x/migration.ts", "tooling"),
        ("src/migration/1700000000000-Init.ts", "tooling"),
        ("src/main/resources/db/migration/V2__backfill.java", "tooling"),
        ("modules/migration/comment.go", "production"),
        # Semgrep rule targets are written to break the rule they test.
        (".semgrep/authz.py", "test"),
        ("semgrep/authz.py", "production"),
        ("src/__generated__/schema.ts", "generated"),
        ("api/user_pb2.py", "generated"),
        ("api/user_grpc.pb.go", "generated"),
        ("Forms/Main.Designer.cs", "generated"),
        ("src/client.generated.ts", "generated"),
        ("esql/src/main/generated/org/x/FooEvaluator.java", "generated"),
        ("compute/src/main/generated-src/org/x/IntBlock.java", "generated"),
        ("target/generated-sources/annotations/X.java", "generated"),
        ("src/generator/emit.py", "production"),  # the generator itself ships
        ("src/native/external/zlib/inflate.c", "vendored"),
        ("src/native/external/libunwind/include/libunwind.h", "vendored"),
        ("src/native/external/rapidjson/prettywriter.hpp", "vendored"),
        # external/ in a non-native tree is a package about external services.
        ("x-pack/inference/src/main/java/org/x/external/http/Sender.java", "production"),
        ("src/pkg/external/client.py", "production"),
        ("sdk/llms/src/providers/vendors/openai.ts", "production"),
        # Python packages that ship copied libraries under _vendor/
        ("src/pip/_vendor/rich/console.py", "vendored"),
        ("setuptools/_vendor/packaging/version.py", "vendored"),
        ("src/poetry/core/_vendor/lark/lark.py", "vendored"),
        ("src/app/_vendors/client.py", "production"),
        ("src/app/my_vendor/client.py", "production"),
        ("src/app/_vendor.py", "production"),
        # Lower-case vendor/ at any depth; another spelling needs a library folder below it
        ("app/vendor/assets/javascripts/select2.js", "vendored"),
        ("Vendor/AFNetworking/AFHTTPClient.m", "vendored"),
        ("ios/App/Vendor/SDWebImage/SDImageCache.m", "vendored"),
        ("src/Presentation/Nop.Web/Areas/Admin/Views/Vendor/Create.cshtml", "production"),
        ("src/Presentation/Nop.Web/Views/Vendor/Info.cshtml", "production"),
        ("src/main/java/com/shop/Vendor.java", "production"),
        # A library copied in under its release below a lib/ or libs/ shelf
        ("libs/reveal.js/6.0.1/plugin/notes/notes.js", "vendored"),
        ("media/libs/highlight.js/11.3.1/highlight.js", "vendored"),
        ("lib/jquery-3.6.0/jquery.js", "vendored"),
        ("app/lib/chartjs/v4.4.1/chart.mjs", "vendored"),
        # ...not an API or schema version, nor a release folder off the shelf
        ("lib/api/v2/client.ts", "production"),
        ("lib/schema/1.2/model.py", "production"),
        ("api/1.2.0/handlers.go", "production"),
        ("libs/core/src/version.rs", "production"),
        ("lib/foo-2.0/x.js", "production"),
        ("lib/jquery-ui-1.13.2/widget.js", "vendored"),
        ("lib/app/module/1.2.3/x.js", "production"),
        # the Dart SDK headers a Flutter FFI plugin vendors under dart-sdk/
        ("pedometer/src/dart-sdk/include/dart_tools_api.h", "vendored"),
        ("src/dart-sdk/include/internal/dart_api_dl_impl.h", "vendored"),
        ("lib/dart_sdk_utils.dart", "production"),
        ("src/dartsdk/x.c", "production"),
        # min/ needs a third-party banner (test below); the path alone is not enough
        ("src/min/app.js", "production"),
        ("lib/min/util.js", "production"),
        ("min/site.css", "production"),
        ("src/min/compute.py", "production"),
        # external/ is vendored at the root or as a native tree's library shelf
        ("src/external/foo.cpp", "production"),
        ("libs/external/x/a.h", "production"),
        ("a/b/External/Foo.cs", "production"),  # a C# wrapper beside the native copy
        ("src/native/external/zlib.cmake", "build"),  # no library directory: a CMake module
        # a bare generated/ only as a build output
        ("app/generated/handlers.py", "production"),
        ("tests/generated/test_x.py", "test"),
        ("src/generated/schema.ts", "production"),
        ("build/generated/source/X.java", "generated"),
        ("build-tools-internal/src/main/java/org/x/Plugin.java", "tooling"),
        ("build-tools/src/main/java/org/x/Task.java", "tooling"),
        ("buildSrc/src/main/kotlin/conventions.gradle.kts", "build"),
        ("buildSrc/src/main/kotlin/Versions.kt", "tooling"),
        ("build-logic/src/main/kotlin/Plugin.kt", "tooling"),
        ("packages/build-tools/src/index.ts", "production"),  # a shipped package
        # a bundler's output, by name; a module about bundles is hand-written
        ("apps/kit/Resources/CanvasA2UI/a2ui.bundle.js", "generated"),
        ("dist/main.bundle.mjs", "generated"),
        ("dist/Main.Bundle.JS", "generated"),
        ("src/Forms/Main.designer.cs", "generated"),
        ("src/logging/diagnostic-support-bundle.ts", "production"),
        # a library release unpacked in a Salesforce static resource, or its source mirror
        ("force-app/main/default/staticresources/Libs/arbor-v0.92/src/etc.js", "vendored"),
        ("StaticResourceSources/arbor-v0.92/lib/arbor.js", "vendored"),
        ("src/staticresources/jquery-ui-1.12.1/ui.js", "vendored"),
        ("force-app/main/default/staticresources/npsp-slds/modal.js", "production"),
        ("force-app/main/default/staticresources/lmsvf/templates.js", "production"),
        ("static/arbor-v0.92/src/etc.js", "production"),  # static resources only
        ("src/api/v1.2/handler.js", "production"),
    ],
)
def test_path_rules(path: str, expected: str) -> None:
    assert code_origin(path) == expected


def test_every_answer_is_one_of_the_eight() -> None:
    assert set(CODE_ORIGINS) == {
        "production",
        "test",
        "vendored",
        "docs_example",
        "generated",
        "tooling",
        "build",
        "data",
    }


def test_precedence_is_generated_vendored_build_test_docs_tooling() -> None:
    assert code_origin("vendor/foo_test.go") == "vendored"
    assert code_origin("third_party/zlib/CMakeLists.txt") == "vendored"
    assert code_origin("tests/fixtures/app/build.gradle") == "build"
    assert code_origin("examples/hello/CMakeLists.txt", is_test=True) == "build"
    assert code_origin("scripts/build.gradle.kts") == "build"
    assert code_origin("docs/tests/test_x.py") == "test"
    assert code_origin("examples/scripts/run.py") == "docs_example"
    assert code_origin("vendor/x.go", "// Code generated by protoc. DO NOT EDIT.\n") == "generated"


def test_stored_test_flag_wins_over_the_path() -> None:
    assert code_origin("src/checks.py", is_test=True) == "test"
    assert code_origin("tests/test_app.py", is_test=False) == "production"


def test_generated_banner_in_the_header() -> None:
    assert code_origin("pkg/x.go", b"// Code generated by stringer. DO NOT EDIT.\n") == "generated"
    assert code_origin("pkg/x.py", '"""Auto-generated by the build."""\n') == "generated"


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("pkg/ttypes.py", "#\n# Autogenerated by Thrift Compiler (0.13.0)\n#\nimport x\n"),
        (
            "src/q.ts",
            "/**\n * Copyright (c) Meta\n *\n * @generated SignedSource<<abc>>\n */\n"
            "export const q = 1;\n",
        ),
        (
            "pkg/x.py",
            "# Copyright 2024 X\n# License: MIT\n# AUTO-GENERATED FILE. DO NOT EDIT.\nx = 1\n",
        ),
        (
            "src/api.ts",
            "/* eslint-disable */\n/**\n * Petstore API\n"
            " * NOTE: This class is auto generated by OpenAPI Generator.\n */\nexport const a = 1;\n",
        ),
        (
            "src/swagger.ts",
            "/* eslint-disable */\n/**\n * Swagger Petstore\n *\n"
            " * Do not edit the class manually.\n */\nexport const a = 1;\n",
        ),
        (
            "lib/firebase_options.dart",
            "// Copyright 2024 X\n// License: MIT\n// File generated by FlutterFire CLI.\n"
            "class DefaultFirebaseOptions {}\n",
        ),
    ],
)
def test_generated_banner_below_a_license(path: str, text: str) -> None:
    assert code_origin(path, text) == "generated"
    # Classification only: ingestion's skip rule still reads the first two lines.
    assert not is_generated_header(text)


@pytest.mark.parametrize(
    "line",
    [
        "# Reads files tagged @generated by tools.",
        "# @generated tags are read by the linter.",
        "# Do not edit the class manually unless the schema changed.",
        "# Auto-generated file list for the registry lives below.",
        "# Autogenerated by a hand-rolled script, then edited.",
        "# File generated by hand once",
        "# File generated by hand.",
    ],
)
def test_generated_tag_must_be_the_banner_line(line: str) -> None:
    text = f"# Copyright 2024 X\n# License: MIT\n{line}\nx = 1\n"
    assert code_origin("pkg/x.py", text) == "production"


def test_browserify_prelude_is_generated() -> None:
    old = """(function e(t,n,r){function s(o,u){if(!n[o]){if(!t[o]){var a=typeof require=="function"&&require;if(!u&&a)return a(o,!0);var f=new Error("Cannot find module '"+o+"'");throw f.code="MODULE_NOT_FOUND",f}return s(o)}return r}})({},{},[]);"""
    newer = """(function(){function r(e,n,t){function o(i,f){if(!n[i]){if(!e[i]){var c="function"==typeof require&&require;if(!f&&c)return c(i,!0);var a=new Error("Cannot find module '"+i+"'");throw a.code="MODULE_NOT_FOUND",a}return r}}return r})()({},{});"""
    assert code_origin("lib/jekyll/livereload.js", old) == "generated"
    assert code_origin("lib/jekyll/livereload.js", newer) == "generated"
    plain = "const req = typeof require === 'function' && require;\nmodule.exports = { req };\n"
    assert code_origin("lib/hand.js", plain) == "production"
    loader = (
        "const req = typeof require === 'function' && require;\n"
        "if (req) {\n"
        "  try { req('optional') }\n"
        "  catch (e) { if (e.code !== 'MODULE_NOT_FOUND') throw e }\n"
        "}\n"
    )
    assert code_origin("lib/hand.js", loader) == "production"


def test_generated_banner_negatives() -> None:
    # A string literal mentioning codegen is not a banner.
    assert code_origin("pkg/x.py", 'MSG = "auto-generated client"\n') == "production"
    # A banner below the second line is not a header.
    assert not is_generated_header("a = 1\nb = 2\n# DO NOT EDIT\n")


def test_binary_content_falls_back_to_the_path() -> None:
    # A zipped Office file has no newlines in its head, like a minified bundle.
    pptx = b"PK\x03\x04\x14\x00\x00\x00\x00\x00ppt/slides/slide1.xml<p:sld>" + b"a" * 5000
    assert code_origin("design/deck.pptx", pptx) == "production"
    assert code_origin("docs/deck.pptx", pptx) == "docs_example"


@pytest.mark.parametrize("period", [".", ""])
@pytest.mark.parametrize("path", ["src/modules/ZoomIt/ZoomIt/resource.h", "src/app/resource.h"])
def test_visual_cpp_resource_header_is_generated_without_skipping_ingestion(
    path: str, period: str
) -> None:
    text = (
        "//{{NO_DEPENDENCIES}}\n"
        f"// Microsoft Visual C++ generated include file{period}\n"
        "// Used by ZoomIt.rc\n"
        "//\n"
        "//////////////////////////////\n"
        "// Non-localizable\n"
        "\n"
        '#define FILE_DESCRIPTION "Sysinternals Screen Magnifier"\n'
        '#define INTERNAL_NAME "ZoomIt"\n'
        '#define ORIGINAL_FILENAME "PowerToys.ZoomIt.exe"\n'
    )
    assert code_origin(path, text) == "generated"
    # The resource IDs must remain in the graph for their includers.
    assert not is_generated_header(text)


@pytest.mark.parametrize(
    "banner",
    [
        "This is auto-generated file. See gen_helpers.py for details.",
        "This is an auto-generated file.",
        "This is an automatically generated file.",
    ],
)
def test_this_is_auto_generated_file_banner_is_generated_without_skipping_ingestion(
    banner: str,
) -> None:
    text = f"/* {banner} */\n\nstatic void *(* const bpf_map_lookup_elem)(void *map, const void *key) = (void *) 1;\n"
    assert code_origin("headers/helper_defs.h", text) == "generated"
    # The declarations must remain in the graph for their includers.
    assert not is_generated_header(text)


def test_prose_about_an_auto_generated_file_is_not_a_banner() -> None:
    text = "/* This is the hand-written companion to the auto-generated file above. */\n\nint add(int a, int b);\n"
    assert code_origin("headers/notes.h", text) == "production"


@pytest.mark.parametrize(
    "comment",
    [
        "Workaround for a Microsoft Visual C++ generated warning",
        "Workaround for Microsoft Visual C++ generated include file.",
        "Microsoft Visual C++ generated include file. See the workaround below.",
    ],
)
def test_visual_cpp_banner_like_prose_stays_production(comment: str) -> None:
    text = f"//{{{{NO_DEPENDENCIES}}}}\n// {comment}\n#define RESOURCE_ID 101\n"
    assert code_origin("src/app/resource.h", text) == "production"
    assert not is_generated_header(text)


_ES_EVALUATOR = (
    "// Copyright Elasticsearch B.V. Licensed under the Elastic License 2.0.\n"
    "package org.elasticsearch.xpack.esql.expression;\n"
    "\n"
    "import java.lang.Override;\n"
    "import org.elasticsearch.compute.data.Block;\n"
    "\n"
    "/**\n"
    " * {@link ExpressionEvaluator} implementation for {@link Greatest}.\n"
    " * This class is generated. Edit {@code EvaluatorImplementer} instead.\n"
    " */\n"
    "public final class GreatestBooleanEvaluator {\n"
)


def test_generated_sentence_in_the_class_doc_comment() -> None:
    path = "server/src/main/java/org/x/GreatestBooleanEvaluator.java"
    assert code_origin(path, _ES_EVALUATOR) == "generated"
    # Ingestion's skip rule still reads the first two lines only.
    assert not is_generated_header(_ES_EVALUATOR)


_GO_LICENSE = "".join(f"// license line {i}\n" for i in range(14))
_GO_PROTO_REST = (
    '// versions:\n// \tprotoc-gen-go v1.28.1\n\npackage demo\n\nimport (\n\t"fmt"\n)\n'
)


def test_go_generated_banner_below_a_license_header() -> None:
    # Online Boutique's genproto/demo.pb.go: the banner sits on line 15.
    text = _GO_LICENSE + "// Code generated by protoc-gen-go. DO NOT EDIT.\n" + _GO_PROTO_REST
    assert code_origin("src/frontend/genproto/demo.pb.go", text) == "generated"
    # Ingestion's skip rule still reads the first two lines only.
    assert not is_generated_header(text)


@pytest.mark.parametrize(
    "line",
    [
        "// Note: code generated by protoc-gen-go. DO NOT EDIT. See the README.",
        "// Code generated by protoc-gen-go. DO NOT EDIT. unless the schema changed",
        "// The code generated here must not drift; DO NOT EDIT the checked-in copy.",
    ],
)
def test_go_generated_phrase_inside_prose_is_not_a_banner(line: str) -> None:
    text = _GO_LICENSE + line + "\n" + _GO_PROTO_REST
    assert code_origin("src/frontend/genproto/demo.pb.go", text) == "production"


def test_generated_sentence_must_sit_in_a_comment() -> None:
    text = 'package x;\n\nString msg = "This file is generated by the build";\n'
    assert code_origin("src/main/java/x/Msg.java", text) == "production"


def test_do_not_edit_below_the_header_is_not_a_banner() -> None:
    text = "package x;\n\nclass T {\n  // DO NOT EDIT this table without the schema\n}\n"
    assert code_origin("src/main/java/x/T.java", text) == "production"


_REF_STUB = (
    "// Licensed to the .NET Foundation under one or more agreements.\n"
    "// ----------------------------------------------------------------\n"
    "// Changes to this file must follow the https://aka.ms/api-review process.\n"
    "// ----------------------------------------------------------------\n"
    "namespace System\n{\n"
    "    public partial struct DateTime\n    {\n"
    "        public DateTime(int year, int month, int day) { throw null; }\n"
)


def test_reference_assembly_stub_is_generated() -> None:
    path = "src/libraries/System.Runtime/ref/System.Runtime.cs"
    assert code_origin(path, _REF_STUB) == "generated"
    body = "namespace L { public class C { public int M() { throw null; } } }\n"
    assert code_origin("src/tools/illink/src/linker/ref/Linker/C.cs", body) == "generated"


def test_reference_stub_needs_the_stub_body_and_the_ref_dir() -> None:
    real = "namespace App { public class Ref { public int M() => 1; } }\n"
    assert code_origin("src/App/ref/Ref.cs", real) == "production"
    assert code_origin("src/libraries/System.Runtime/src/DateTime.cs", _REF_STUB) == "production"
    assert code_origin("src/libraries/System.Runtime/ref/System.Runtime.cs") == "production"


def test_path_only_vendored_or_generated() -> None:
    assert is_vendored_or_generated_path("src/native/external/zlib/trees.c")
    assert is_vendored_or_generated_path("esql/src/main/generated/X.java")
    assert is_vendored_or_generated_path("pedometer/src/dart-sdk/include/dart_api_dl.c")
    assert not is_vendored_or_generated_path("pedometer/src/health_connect/foo.c")
    assert not is_vendored_or_generated_path("src/Monaco/monacoSRC/min/vs/loader.js")
    assert not is_vendored_or_generated_path("src/pkg/external/client.py")
    assert not is_vendored_or_generated_path("tests/test_app.py")
    assert is_vendored_or_generated_path("src/staticresources/Libs/arbor-v0.92/src/etc.js")
    assert not is_vendored_or_generated_path("src/staticresources/Libs/npsp-slds/modal.js")


@pytest.mark.parametrize("header", [_JQUERY, _TYPEAHEAD])
@pytest.mark.parametrize(
    "folder",
    [
        "docs/_static",
        "static/js",
        "assets",
        "public/lib",
        "force-app/main/default/staticresources/Bootstrap/js",
        "StaticResourceSources/jquery",
    ],
)
def test_third_party_header_under_asset_dirs_is_vendored(header: str, folder: str) -> None:
    assert code_origin(f"{folder}/lib.js", header) == "vendored"


def test_third_party_header_outside_asset_dirs_stays() -> None:
    assert code_origin("src/lib.js", _JQUERY) == "production"
    assert code_origin("src/lib.js", _JQUERY, project="app") == "production"


_SORTTABLE = (
    "/*\n"
    "  SortTable\n"
    "  version 2\n"
    "  7th April 2007\n"
    "  Stuart Langridge, http://www.kryogenix.org/code/browser/sorttable/\n"
    "\n"
    "  Thanks to many, many people for contributions and suggestions.\n"
    "  Licenced as X11: http://www.kryogenix.org/code/browser/licence.html\n"
    "  This basically means: do anything you want with it.\n"
    "*/\n"
    "var stIsIE = /*@cc_on!@*/false;\n"
)


def test_third_party_js_under_resources_dir_is_vendored() -> None:
    path = "jvm/core/src/main/resources/org/scalatest/sorttable.js"
    assert code_origin(path, _SORTTABLE) == "vendored"
    assert code_origin(path, _SORTTABLE, project="scalatest") == "vendored"
    assert code_origin("src/main/resources/org/example/lib.js", _JQUERY) == "vendored"

    own = (
        "// Copyright (c) 2024 Example Contributors.\n"
        "// Licensed under the Apache License, Version 2.0.\n"
        "function initTable() {}\n"
    )
    assert code_origin(path, own) == "production"
    assert (
        code_origin("src/main/resources/org/example/helper.js", own, project="example")
        == "production"
    )
    versioned_first_party = (
        "// Copyright (c) 2024 Example. Generated by tool v1.2\nfunction initTable() {}\n"
    )
    assert (
        code_origin("src/main/resources/org/example/helper.js", versioned_first_party)
        == "production"
    )


_JSON_HPP = (
    "/*\n"
    "    __ _____ _____ _____\n"
    " __|  |   __|     |   | |  JSON for Modern C++\n"
    "|  |  |__   |  |  | | | |  version 3.11.2\n"
    "|_____|_____|_____|_|___|  https://github.com/nlohmann/json\n"
    "*/\n"
    "// Copyright (c) 2013-2022 Niels Lohmann <https://nlohmann.me>\n"
    "// SPDX-License-Identifier: MIT\n"
    "#pragma once\n"
)
_JSON_HPP_311 = (
    "//     __ _____ _____ _____\n"
    "//  __|  |   __|     |   | |  JSON for Modern C++\n"
    "// |  |  |__   |  |  | | | |  version 3.11.2\n"
    "// |_____|_____|_____|_|___|  https://github.com/nlohmann/json\n"
    "//\n"
    "// SPDX-FileCopyrightText: 2013-2022 Niels Lohmann <https://nlohmann.me>\n"
    "// SPDX-License-Identifier: MIT\n"
    "#pragma once\n"
)
_EXPRTK = (
    "/*\n"
    " ******************************************************************\n"
    " *           C++ Mathematical Expression Toolkit Library          *\n"
    " * Author: Arash Partow (1999-2024)                               *\n"
    " * URL: https://www.partow.net/programming/exprtk/index.html      *\n"
    " * Copyright notice:                                              *\n"
    " * Free use of the C++ Mathematical Expression Toolkit Library is *\n"
    " * permitted under the guidelines and in accordance with the most *\n"
    " * current version of the MIT License.                            *\n"
    " ******************************************************************\n"
    "*/\n"
    "#ifndef INCLUDE_EXPRTK_HPP\n"
)


@pytest.mark.parametrize(
    ("path", "header"),
    [
        ("src/json.hpp", _JSON_HPP),
        ("src/json.hpp", _JSON_HPP_311),
        ("src/modules/calc/exprtk.hpp", _EXPRTK),
        ("scripts/jquery.js", _JQUERY),
    ],
)
def test_single_file_library_outside_asset_dirs_is_vendored(path: str, header: str) -> None:
    assert code_origin(path, header, project="PowerToys") == "vendored"
    # Without the project name the repository's own banner cannot be told apart.
    assert code_origin(path, header) != "vendored"


def test_own_single_header_banner_is_not_vendored() -> None:
    for header in (_JSON_HPP, _JSON_HPP_311):
        assert code_origin("include/nlohmann/json.hpp", header, project="json") == "production"
    own = (
        "// Acme Widgets v2.1\n"
        "// Copyright (c) 2024 Acme Corp. Licensed under the MIT License.\n"
        "#pragma once\n"
    )
    assert code_origin("include/acme/widgets.hpp", own, project="acme-widgets") == "production"


@pytest.mark.parametrize(
    "comment",
    [
        "// Implements widgets protocol v1.2, see RFC 7230 section 3.1",
        "// https://github.com/acme/widgets/blob/main/src/widgets.h",
        "// Widgets for the engine. https://acme.dev/engine/",
    ],
)
def test_own_header_without_its_project_name_is_not_vendored(comment: str) -> None:
    head = f"// Copyright 2020 Acme Corp.\n// MIT License\n{comment}\n#pragma once\n"
    assert code_origin("src/widgets.h", head, project="engine-core") == "production"


def test_license_version_is_not_a_release_banner() -> None:
    apache = (
        "// Copyright 2017 The Abseil Authors.\n"
        '// Licensed under the Apache License, Version 2.0 (the "License");\n'
        "#pragma once\n"
    )
    assert code_origin("absl/base/macros.h", apache, project="abseil-cpp") == "production"
    assert code_origin("static/js/chat.js", apache) == "production"
    lgpl = "/* Copyright Acme. Under either version 2.1 of the License, or later. */\n"
    assert code_origin("static/app.js", lgpl) == "production"


@pytest.mark.parametrize(
    "path",
    [
        "include/spdlog/fmt/bundled/format.h",
        "extern/agg24-svn/include/agg_basics.h",
        "src/3rdparty/zlib/inflate.c",
        "lib/3rd_party/lua/lapi.c",
    ],
)
def test_native_library_shelves_are_vendored(path: str) -> None:
    assert code_origin(path) == "vendored"


def test_bundled_and_extern_count_only_for_c_and_cpp() -> None:
    assert code_origin("src/main/java/io/javalin/plugin/bundled/CorsPlugin.kt") == "production"
    assert code_origin("extern/client.go") == "production"
    # Below the root, ``extern/`` is as often a library's own C API.
    assert code_origin("include/foo/extern/api.h") == "production"


@pytest.mark.parametrize(
    "path",
    [
        "thirdparty/zstd/common/zstd_common.c",
        "Engine/Source/ThirdParty/zlib/zlib-1.2.13/zlib.h",
        "Engine/Plugins/Media/Foo/Source/ThirdParty/Bar/bar.h",
        "Code/3rdParty/rapidxml/rapidxml.hpp",
        "modules/text/third_party/icu/icu.cpp",
    ],
)
def test_engine_third_party_trees_are_vendored_at_any_depth(path: str) -> None:
    assert code_origin(path) == "vendored"


def _library(root, path: str, license_dir: str | None) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text("int x;\n")
    if license_dir is not None:
        (root / license_dir).mkdir(parents=True, exist_ok=True)
        (root / license_dir / "LICENSE.txt").write_text("MIT\n")


@pytest.mark.parametrize(
    ("path", "license_dir"),
    [
        ("libs/extern/zstd/lib/zstd.c", "libs/extern/zstd"),
        ("src/contrib/minizip/unzip.c", "src/contrib/minizip"),
        ("contrib/boost/libs/core/x.hpp", "contrib/boost"),
        ("libs/external/x/a.h", "libs/external/x"),
    ],
)
def test_licensed_library_under_an_external_shelf_is_vendored(
    tmp_path, path: str, license_dir: str
) -> None:
    _library(tmp_path, path, license_dir)
    assert code_origin(path, repo_root=tmp_path) == "vendored"
    # The path alone cannot see the license, so it keeps the path rules' answer.
    assert code_origin(path) == "production"


def test_own_file_added_into_a_versioned_library_stays_production() -> None:
    path = "libs/reveal.js/6.0.1/plugin/slides-kit-languages.js"
    assert code_origin(path, project="slides-kit") == "production"
    assert code_origin("libs/reveal.js/6.0.1/plugin/notes.js", project="slides-kit") == "vendored"
    # Without the project, the path alone reads it as part of the copy.
    assert is_vendored_or_generated_path(path)


_SPDX_LIBRARY = "/* SPDX-License-Identifier: (LGPL-2.1 OR BSD-2-Clause) */\n#ifndef X\n"


def test_spdx_tag_matching_a_named_license_beside_it_is_vendored(tmp_path) -> None:
    (tmp_path / "net/xdp/headers").mkdir(parents=True)
    (tmp_path / "net/xdp/headers/LICENSE.BSD-2-Clause").write_text("")
    path = "net/xdp/headers/bpf_helpers.h"
    assert code_origin(path, _SPDX_LIBRARY, repo_root=tmp_path) == "vendored"
    # The tool that fetched them carries the repository's own tag.
    own = "// Copyright (c) Acme\n// SPDX-License-Identifier: BSD-3-Clause\npackage headers\n"
    assert code_origin("net/xdp/headers/update.go", own, repo_root=tmp_path) == "production"
    # Without the checkout the license file cannot be seen.
    assert code_origin(path, _SPDX_LIBRARY) == "production"


@pytest.mark.parametrize(
    ("title", "tag", "named", "origin"),
    [
        ("MIT License", "MIT", "LICENSE-MIT", "production"),
        ("GNU GENERAL PUBLIC LICENSE Version 3", "GPL-3.0-only", "COPYING.GPL-3.0", "production"),
        ("Apache License Version 2.0", "Apache-2.0", "LICENSE-APACHE-2.0", "production"),
        ("BSD 3-Clause License", "MIT", "LICENSE-MIT", "vendored"),
        ("Copyright (c) 2024 Acme", "MIT", "LICENSE-MIT", "vendored"),
    ],
)
def test_named_copy_of_the_root_license_is_the_repositorys(
    tmp_path, title: str, tag: str, named: str, origin: str
) -> None:
    (tmp_path / "LICENSE").write_text(title + "\n\nPermission is hereby granted.\n")
    (tmp_path / "src/native").mkdir(parents=True)
    (tmp_path / "src/native" / named).write_text("")
    head = "/* SPDX-License-Identifier: " + tag + " */\n"
    assert code_origin("src/native/a.c", head, repo_root=tmp_path) == origin


def test_own_package_with_named_licenses_stays_production(tmp_path) -> None:
    head = "// SPDX-License-Identifier: MIT OR Apache-2.0\n"
    crate = tmp_path / "crates/foo"
    crate.mkdir(parents=True)
    for name in ("LICENSE-MIT", "LICENSE-APACHE", "Cargo.toml"):
        (crate / name).write_text("")
    assert code_origin("crates/foo/lib.rs", head, repo_root=tmp_path) == "production"
    # The root carries the same named licenses: the tags are the repository's.
    (crate / "Cargo.toml").unlink()
    (tmp_path / "LICENSE-MIT").write_text("")
    (tmp_path / "LICENSE-APACHE").write_text("")
    assert code_origin("crates/foo/lib.rs", head, repo_root=tmp_path) == "production"


@pytest.mark.parametrize(
    ("license_path", "path"),
    [
        # A bare LICENSE names no license.
        ("net/headers/LICENSE", "net/headers/a.h"),
        # The repository's root license is its own.
        ("LICENSE.BSD-2-Clause", "a.h"),
        # A named license in another folder says nothing about this one.
        ("net/LICENSE.BSD-2-Clause", "net/headers/a.h"),
        # LICENSE.txt is named for no license.
        ("net/headers/LICENSE.txt", "net/headers/a.h"),
    ],
)
def test_spdx_tag_without_a_named_license_beside_it_stays_production(
    tmp_path, license_path: str, path: str
) -> None:
    (tmp_path / license_path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / license_path).write_text("")
    assert code_origin(path, _SPDX_LIBRARY, repo_root=tmp_path) == "production"


@pytest.mark.parametrize(
    ("path", "marker"),
    [
        ("vendors/System.Device.Location/GeoCoordinate.cs", "System.Device.Location.csproj"),
        ("vendors/Acme.Shared/Models/Order.cs", "Acme.Shared.csproj"),
        ("Vendors/zlib/inflate.c", "LICENSE"),
    ],
)
def test_project_under_a_vendors_shelf_is_vendored(tmp_path, path: str, marker: str) -> None:
    lib = tmp_path / "/".join(path.split("/")[:2])
    (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / path).write_text("x")
    (lib / marker).write_text("")
    assert code_origin(path, repo_root=tmp_path) == "vendored"
    assert is_vendored_or_generated_path(path, repo_root=tmp_path)
    # The path alone cannot see the project, so a plural vendors/ stays production.
    assert code_origin(path) == "production"


@pytest.mark.parametrize(
    ("path", "marker"),
    [
        # A first-party module about vendors carries no project of its own.
        ("vendors/api/views.py", None),
        ("sdk/llms/src/providers/vendors/openai/client.ts", None),
        # A file directly in vendors/ is the repository's own.
        ("vendors/models.py", "vendors/package.json"),
        # The repository's own manifest sits above the shelf, not in a project below it.
        ("app/vendors/billing/invoice.ts", "app/package.json"),
        # Below the root, vendors/ holds a monorepo's own adapter packages.
        ("packages/vendors/stripe/index.ts", "packages/vendors/stripe/package.json"),
    ],
)
def test_vendors_without_a_project_below_stays_production(
    tmp_path, path: str, marker: str | None
) -> None:
    (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / path).write_text("x")
    if marker:
        (tmp_path / marker).write_text("")
    assert code_origin(path, repo_root=tmp_path) == "production"


@pytest.mark.parametrize(
    ("path", "license_dir"),
    [
        # A monorepo's own library directory carries no license of its own.
        ("libs/external/x/a.h", None),
        ("contrib/pg_stat_statements/pg_stat_statements.c", None),
        # A file directly in a lower-case shelf is the repository's own glue.
        ("a/b/external/Foo.cpp", "a/b/external"),
        # The repository's license sits above the shelf, not in a library under it.
        ("src/external/api/client.cpp", ""),
        # Only C and C++ trees copy libraries in by hand like this.
        ("src/external/sdk/client.py", "src/external/sdk"),
        ("src/main/java/org/x/external/http/Sender.java", "src/main/java/org/x/external/http"),
    ],
)
def test_external_shelf_without_a_licensed_library_stays_production(
    tmp_path, path: str, license_dir: str | None
) -> None:
    _library(tmp_path, path, license_dir)
    assert code_origin(path, repo_root=tmp_path) == "production"


@pytest.mark.parametrize(
    "path",
    [
        "Plugins/Overlay/External/ImGui/v1.82/imgui/imgui.cpp",
        "Engine/Core/External/TaskDeque/Deque.h",
        "TestFramework/External/stb_truetype.h",
        "TestFramework/External/Perlin.cpp",
        "Demo/Contrib/fastlz/fastlz.c",
        "Demo/Contrib/stb_truetype.h",
        "Code/Externals/md5/md5.h",
        r"Engine\External\zlib\inflate.c",
    ],
)
def test_c_and_cpp_under_a_capitalised_library_shelf_are_vendored(path: str) -> None:
    # No license file needed: the capitalised shelf name is the evidence.
    assert code_origin(path) == "vendored"
    assert is_vendored_or_generated_path(path)


def test_generator_output_on_a_library_shelf_stays_generated() -> None:
    assert code_origin("Plugins/X/External/Lib/moc_window.cpp") == "generated"


@pytest.mark.parametrize(
    "path",
    [
        "src/contrib/feature/module.cpp",  # lower case: a project's own module
        "libs/external/net/client.h",
        "Game/External/Wrapper.cs",  # other languages keep first-party code there
        "apps/desktop/src/Contrib/hooks/use.ts",
        "Engine/External/notes.md",
    ],
)
def test_other_shelves_and_languages_stay_production(path: str) -> None:
    assert code_origin(path) != "vendored"


@pytest.mark.parametrize(
    ("path", "marker"),
    [
        # A source file named like a license is the library's own code.
        ("contrib/mymod/other.cpp", "contrib/mymod/license_check.cpp"),
        ("libs/external/net/x.cpp", "libs/external/net/license.h"),
        # A license above an inner shelf belongs to the outer module, not the library.
        ("contrib/ours/external/lib/a.c", "contrib/ours/LICENSE"),
    ],
)
def test_license_marker_must_be_a_license_under_the_innermost_shelf(
    tmp_path, path: str, marker: str
) -> None:
    _library(tmp_path, path, None)
    (tmp_path / marker).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / marker).write_text("x")
    assert code_origin(path, repo_root=tmp_path) == "production"


@pytest.mark.parametrize(
    "path",
    [
        "Source/Game/Public/MyActor.generated.h",
        "Source/Game/Private/MyActor.gen.cpp",
        "Intermediate/Build/Win64/UnrealEditor/Inc/Game/UHT/MyActor.gen.cpp",
        "Plugins/Foo/Intermediate/Build/Win64/UE4Editor/Inc/Foo/Foo.init.gen.cpp",
        "Intermediate/Build/Win64/UnrealEditor/Inc/Game/UHT/Game.init.cpp",
        "src/moc_mainwindow.cpp",
        "src/qrc_resources.cpp",
        "src/mainwindow.moc",
    ],
)
def test_unreal_and_qt_generator_output_is_generated(path: str) -> None:
    assert code_origin(path) == "generated"
    assert is_vendored_or_generated_path(path)


@pytest.mark.parametrize(
    "path",
    [
        # uic's ``ui_<form>.h`` needs its banner: games keep hand-written ui_*.h.
        "code/ui/ui_local.h",
        "code/ui/ui_main.c",
        "src/ui_mainwindow.h",
        "src/moc_utils.py",
        "src/intermediate/lower.cpp",
    ],
)
def test_generator_like_names_stay_production(path: str) -> None:
    assert code_origin(path) == "production"


@pytest.mark.parametrize(
    ("path", "text"),
    [
        (
            "src/ui_mainwindow.h",
            "/********************************************************************************\n"
            "** Form generated from reading UI file 'mainwindow.ui'\n"
            "**\n** Created by: Qt User Interface Compiler version 6.5.0\n",
        ),
        (
            "src/moc/widget.cpp",
            "/****************************************************************************\n"
            "** Meta object code from reading C++ file 'widget.h'\n",
        ),
        (
            "src/resources.cpp",
            "/****************************************************************************\n"
            "** Resource object code\n**\n** Created by: The Resource Compiler for Qt\n",
        ),
        (
            "Source/Game/MyActor.cpp",
            "/*===========================================================================\n"
            "\tGenerated code exported from UnrealHeaderTool.\n"
            "\tDO NOT modify this manually! Edit the corresponding .h files instead!\n",
        ),
    ],
)
def test_unreal_and_qt_banners_are_generated(path: str, text: str) -> None:
    assert code_origin(path, text) == "generated"


def test_qt_banner_wording_in_prose_stays_production() -> None:
    text = "// This widget shows the form generated from reading UI file input.\nint x;\n"
    assert code_origin("src/form_view.cpp", text) == "production"
    banner = "/*****\n** Form generated from reading UI file 'a.ui'\n"
    assert code_origin("src/form.py", banner) == "production"


_RAGEL_C = (
    "\n"
    '#line 1 "ext/puma_http11/http11_parser.rl"\n'
    "/**\n * Copyright (c) 2005 Zed A. Shaw\n */\n"
    '#include "http11_parser.h"\n'
)
_BISON_C = (
    "/* A Bison parser, made by GNU Bison 3.8.2.  */\n\n"
    "/* Bison implementation for Yacc-like parsers in C */\n"
    "#define YYBISON 30802\n"
)
_FLEX_C = (
    '#line 2 "lex.yy.c"\n\n'
    "#define  YY_INT_ALIGNED short int\n\n"
    "/* A lexical scanner generated by flex */\n\n"
    "#define FLEX_SCANNER\n"
)
_YACC_C = '#include <stdio.h>\n#line 2 "gram.y"\nstatic int yylex(void);\n'


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("ext/puma_http11/http11_parser.c", _RAGEL_C),
        ("src/parse.c", _BISON_C),
        ("src/parse.h", _BISON_C),
        ("src/scan.c", _FLEX_C),
        ("src/gram.cc", _YACC_C),
    ],
)
def test_parser_generator_output_is_generated(path: str, text: str) -> None:
    assert code_origin(path, text) == "generated"


@pytest.mark.parametrize(
    "text",
    [
        '\n// line 1 "ext/puma_http11/http11_parser.java.rl"\npackage org.jruby.puma;\n',
        '// line 42 "parser.rl"\nclass Parser {}\n',
        '\t//\tline\t2\t"parser.rl"\r\nclass Parser {}\r\n',
        "\n" * 9 + '// line 1 "parser.rl"\n',
    ],
)
def test_ragel_java_output_is_generated(text: str) -> None:
    assert code_origin("ext/puma_http11/org/jruby/puma/Http11Parser.java", text) == "generated"
    assert not is_generated_header(text)


@pytest.mark.parametrize(
    "text",
    [
        "package app;\nclass Parser {}\n",
        '// line 1 "Foo.java"\nclass Parser {}\n',
        '// line 1 "parser.y"\nclass Parser {}\n',
        '// line 1 "parser.l"\nclass Parser {}\n',
        '// line 1 "parser.rl.bak"\nclass Parser {}\n',
        '// See line 1 "parser.rl"\nclass Parser {}\n',
        r'String marker = "// line 1 \"parser.rl\"";',
        '#line 1 "parser.rl"\nclass Parser {}\n',
        "\n" * 10 + '// line 1 "parser.rl"\n',
        "// filler\n" * 410 + '// line 1 "parser.rl"\n',
    ],
)
def test_java_without_ragel_header_stays_production(text: str) -> None:
    assert code_origin("src/Parser.java", text) == "production"


@pytest.mark.parametrize("path", ["src/parser.c", "src/parser.kt", "src/parser.py"])
def test_ragel_line_comment_is_java_only(path: str) -> None:
    assert code_origin(path, '// line 1 "parser.rl"\n') == "production"


@pytest.mark.parametrize("path", ["src/parser.c", "src/parser.cc"])
@pytest.mark.parametrize("suffix", ["rl", "y", "yy", "l", "ll"])
def test_c_and_cpp_grammar_directives_stay_generated(path: str, suffix: str) -> None:
    assert code_origin(path, f'#line 1 "parser.{suffix}"\n') == "generated"


@pytest.mark.parametrize(
    "text",
    [
        '#line 1 "src/parser.c"\nint parse(void) { return 0; }\n',
        '#line 40 "util.h"\nint helper(void);\n',
        "int a;\n" * 12 + '#line 1 "late.rl"\n',
    ],
)
def test_line_directive_to_c_source_is_not_generated(text: str) -> None:
    assert code_origin("src/parser.c", text) == "production"


def test_line_directive_rule_is_c_and_cpp_only() -> None:
    assert code_origin("src/parser.py", '#line 1 "x.rl"\nx = 1\n') == "production"


_LLPARSE_C = (
    "/* Additional changes for SwiftNIO:\n"
    "    - prefixed all symbols by 'c_nio_'\n"
    "*/\n"
    "#include <stdlib.h>\n"
    "#include <stdint.h>\n"
    "#include <string.h>\n"
    "\n"
    "typedef int (*llhttp__internal__span_cb)(void);\n"
    "\n"
    "static const unsigned char llparse_blob0[] = {\n"
    "  'o', 'n'\n"
    "};\n"
)


@pytest.mark.parametrize("path", ["Sources/CNIOLLHTTP/c_nio_llhttp.c", "deps/llhttp/llhttp.cc"])
def test_llparse_output_is_generated(path: str) -> None:
    assert code_origin(path, _LLPARSE_C) == "generated"
    assert not is_generated_header(_LLPARSE_C)


def test_aligned_llparse_blob_is_generated() -> None:
    text = "#include <stdint.h>\nstatic const unsigned char ALIGN(16) llparse_blob1[] = {\n"
    assert code_origin("src/llhttp.c", text) == "generated"


@pytest.mark.parametrize(
    "text",
    [
        "/* Tables follow llparse's llparse_blob0 layout. */\nint parse(void);\n",
        "// static const unsigned char llparse_blob0[] = {\nint parse(void);\n",
        'const char *s = "static const unsigned char llparse_blob0[]";\n',
        "static const unsigned char my_blob0[] = { 0 };\n",
    ],
)
def test_llparse_mention_stays_production(text: str) -> None:
    assert code_origin("src/http_parser.c", text) == "production"


def test_llparse_rule_is_c_and_cpp_only() -> None:
    text = "static const unsigned char llparse_blob0[] = {\n"
    assert code_origin("src/parser.py", text) == "production"


def test_own_license_header_is_not_vendored() -> None:
    assert code_origin("static/js/boot.js", _OWN_HEADER) == "production"
    assert code_origin("docs/_static/boot.js", _OWN_HEADER) == "docs_example"


def test_own_release_banner_is_not_vendored() -> None:
    banner = "/*! acme v1.2.0 | (c) Acme | MIT License */\n"
    assert code_origin("static/acme.js", banner, project="acme") == "production"
    assert code_origin("static/acme.js", banner, project="other") == "vendored"


def test_own_banner_matches_the_project_name_loosely() -> None:
    banner = "/*! MyLib v2.0.1 | (c) Someone | MIT License */\n"
    assert code_origin("static/mylib.js", banner, project="my-lib") == "production"
    assert code_origin("static/mylib.js", banner, project="my_lib") == "production"


def test_header_banner_must_sit_in_a_comment() -> None:
    # A version string in code with a copyright assignment is not a banner.
    text = 'copyright = "2010 Pallets"\nrelease = "Flask 3.0.1"\n'
    assert code_origin("docs/conf.py", text) == "docs_example"
    assert code_origin("static/conf.py", text) == "production"


def test_header_is_read_from_the_first_twenty_lines_only() -> None:
    text = "\n" * 25 + _JQUERY
    assert code_origin("static/js/lib.js", text) == "production"


def test_windows_separators() -> None:
    assert code_origin("docs_src\\tutorial\\app.py") == "docs_example"


def test_generator_inputs_are_not_their_output() -> None:
    # A template carries the banner it stamps on its output.
    assert code_origin("compute/src/main/java/org/x/X-Block.java.st", _ES_EVALUATOR) == (
        "production"
    )
    # A generator script holds the banner in a string, after its own code.
    script = (
        "import os\n"
        "from util import write\n"
        "\n"
        'PROLOG = """// Licensed under MIT.\n'
        "/*\n"
        "This file is generated using the logic from genEvents.py\n"
        '*/"""\n'
    )
    assert code_origin("src/codegen/genEvents.py", script) == "production"


def test_generated_sentence_about_an_import_is_not_a_banner() -> None:
    text = (
        "/**\n * @license\n * Copyright Google LLC\n */\n\n"
        "import {signal} from '@angular/core';\n"
        "// This file is generated at build-time, error is expected here.\n"
        "import MANIFEST from '../assets/api/manifest.json';\n"
        "\n"
        "export class ApiManager {}\n"
    )
    assert code_origin("adev/src/app/api-manager.service.ts", text) == "production"


_MONACO = (
    "/*!-----------------------------------------------------------\n"
    " * Copyright (c) Microsoft Corporation. All rights reserved.\n"
    " * Version: 0.47.0(69991d66135e4a1fc1cf0b1ac4ad25d429866a0d)\n"
    " * Released under the MIT license\n"
    " *-----------------------------------------------------------*/"
    'define("vs/base/common/worker/simpleWorker.nls.de",{});\n'
)


def test_minified_tree_needs_a_third_party_banner() -> None:
    assert code_origin("src/Monaco/monacoSRC/min/vs/loader.js", _MONACO, project="PowerToys") == (
        "vendored"
    )
    assert code_origin("src/min/app.js", "export function boot() {}\n") == "production"
    assert code_origin("src/min/app.js", _OWN_HEADER, project="acme") == "production"


@pytest.mark.parametrize(
    "line",
    [
        "// This file is generated when you run make docs.",
        "// This file was generated once, then edited by hand.",
        "// This class is generated on demand by the factory below.",
    ],
)
def test_generated_sentence_needs_a_machine_output_completion(line: str) -> None:
    text = "package x;\n\n" + line + "\npublic class A {}\n"
    assert code_origin("src/main/java/x/A.java", text) == "production"


@pytest.mark.parametrize(
    "line",
    [
        "// This file is generated by GenerateTests.csx.",
        "// This file is auto-generated from a template file.",
        "// WARNING: This file is generated and should not be modified directly.",
        "// THIS FILE IS GENERATED. DO NOT HAND EDIT.",
    ],
)
def test_generated_sentence_completions(line: str) -> None:
    text = "using System;\n\n" + line + "\nnamespace A {}\n"
    assert code_origin("src/A.cs", text) == "generated"


def test_reference_stub_markers_are_anchored() -> None:
    mention = (
        "namespace L { // callers may throw null; see docs\n public class C { int M() => 1; } }\n"
    )
    assert code_origin("src/Lib/ref/C.cs", mention) == "production"


@pytest.mark.parametrize(
    "path",
    [
        "build.gradle.kts",
        "ktor-server/ktor-server-core/build.gradle.kts",
        "settings.gradle",
        "gradle/plugins/ktorbuild.kmp.gradle.kts",
        "caffeine/build.gradle",
        "pom.xml",
        "server/pom.xml",
        "CMakeLists.txt",
        "src/lib/CMakeLists.txt",
        "cmake/FindOpenSSL.cmake",
        "Makefile",
        "src/Makefile.am",
        "rules.mk",
        "meson.build",
        "BUILD",
        "pkg/BUILD.bazel",
        "tools/defs.bzl",
        "Directory.Build.props",
        "src/Directory.Build.targets",
        "eng/Versions.props",
        "build.rs",
        "crates/core/build.rs",
        "Cargo.toml",
        "setup.py",
        "noxfile.py",
        "magefile.go",
        "Package.swift",
        "Package@swift-6.0.swift",
        "Package@swift-5.10.swift",
        "Package@swift-6.swift",
        "Package@swift-6.0.1.swift",
        "sub/Package@swift-6.0.swift",
        "webpack.config.js",
        "packages/app/vite.config.mts",
        "rollup.config.prod.mjs",
        "gulpfile.js",
        "Rakefile",
        "SConstruct",
        "system/camerad/SConscript",
        "foo.gemspec",
        "build.cake",
        "build/tasks.cake",
        "Source/Game/Game.Build.cs",
        "Source/Game.Target.cs",
        "Source/GameEditor.Target.cs",
    ],
)
def test_build_files_by_type(path: str) -> None:
    assert is_build_file(path)
    assert code_origin(path) == "build"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        # Near misses: code named like a build step, which ships.
        ("src/build.rs", "production"),  # a ``mod build;``, not a Cargo build script
        ("homeassistant/setup.py", "production"),  # a nested setup.py is a module
        ("src/build/compiler.ts", "production"),  # a build/ module of the source tree
        ("src/builder.py", "production"),
        ("src/gradle/GradlePlugin.java", "production"),
        ("lib/webpack.js", "production"),
        ("src/makefile_parser.py", "production"),
        ("src/cmake.py", "production"),
        ("app/props.ts", "production"),
        ("src/Button.props.ts", "production"),
        ("cake.cs", "production"),  # an app named cake, not a Cake script
        ("src/Cake/CakeHost.cs", "production"),
        ("Source/Game/Private/BuildCsParser.cs", "production"),
        ("src/BuildInfo.java", "production"),
        ("src/main/kotlin/Settings.kt", "production"),
        ("lib/rake_task.rb", "production"),
        ("src/vite.ts", "production"),
        ("cmd/build/main.go", "tooling"),
        ("src/BUILD.md", "production"),
        ("PackageManager.swift", "production"),
        ("Package+Extensions.swift", "production"),
        ("Sources/Alamofire/PackageManager.swift", "production"),
    ],
)
def test_build_near_misses_are_not_build_files(path: str, expected: str) -> None:
    assert not is_build_file(path)
    assert code_origin(path) == expected


def test_migration_paths() -> None:
    assert is_migration_path("app/migrations/0001_initial.py")
    assert is_migration_path("db/migrate/20240101_add.rb")
    assert is_migration_path("alembic/versions/abc.py")
    assert not is_migration_path("api/versions/v1.py")
    assert not is_migration_path("src/migrate.py")


def test_singular_migration_dir_needs_numbered_entries() -> None:
    assert is_migration_path("packages/database/migration/20240101_add_x/migration.ts")
    assert is_migration_path("src/migration/1700000000000-Init.ts")
    assert is_migration_path("db/migration/V1__init.java")
    # An importer that migrates a user's data from another service ships.
    assert not is_migration_path("modules/migration/comment.go")
    assert not is_migration_path("src/migration/index.ts")
    assert not is_migration_path("src/migration.ts")
    assert not is_migration_path("src/migration/1password.ts")


def test_prefixed_migration_dirs_under_db() -> None:
    # Rails keeps retired and data migrations in prefixed directories under db/.
    assert is_migration_path("db/old_migrations/x.rb")
    assert is_migration_path("db/data_migrations/x.rb")
    # Elsewhere a name containing or ending in "migrations" is ordinary source.
    assert not is_migration_path("app/migrations_helper/x.rb")
    assert not is_migration_path("src/django_test_migrations/logic.py")
    assert not is_migration_path("django_test_migrations/contrib/unittest_case.py")


def test_ship_rank_puts_product_code_first_and_tests_last() -> None:
    assert ship_rank("src/app.py") == 0
    assert ship_rank("build.gradle.kts") == 1
    assert ship_rank("scripts/release.py") == 1
    assert ship_rank("vendor/x/y.go") == 1
    assert ship_rank("tests/test_app.py") == 2


def test_build_rs_under_src_is_a_dead_code_root_but_keeps_its_origin() -> None:
    # A crate root under src/ (rust-lang/rust) is never flagged as dead...
    assert is_build_file("src/bootstrap/build.rs")
    assert is_build_file("src/tools/x/build.rs")
    # ...but only a build.rs with no src/ above it leaves the fix lists.
    assert code_origin("src/bootstrap/build.rs") == "production"
    assert code_origin("crates/cli/src/commands/build.rs") == "production"
    assert not is_build_file("src/build.rs")


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        # A deps/ directory holding a library is a vendored copy.
        ("deps/wslay/lib/wslay_event.c", "vendored"),
        ("internal/warpc/deps/parson/parson.c", "vendored"),
        ("deps/deps.go", "production"),  # hugo's own package named deps
        # C and C++ only: a first-party deps package elsewhere stays production.
        ("internal/deps/resolver/resolve.go", "production"),
        ("src/deps/graph/mod.rs", "production"),
        ("lib/deps/tree/walk.js", "production"),
        ("deps/wslay.c", "production"),  # directly in deps/, no library directory
        ("src/deps.py", "production"),
        # Benchmarks beside the code they measure are tooling.
        ("absl/synchronization/mutex_benchmark.cc", "tooling"),
        ("absl/random/internal/randen_benchmarks.cc", "tooling"),
        ("absl/synchronization/mutex.cc", "production"),
        ("src/benchmark_runner.py", "production"),
        # Cargo builds every crate's examples/ as example targets.
        ("crates/grep/examples/simplegrep.rs", "docs_example"),
        ("apps/examples/desktop-app/src-tauri/src/main.rs", "docs_example"),
        ("crates/core/src/examples/registry.rs", "production"),  # a module of the crate
        ("pkg/x/examples/a.py", "docs_example"),
        ("src/main/kotlin/org/example/App.kt", "production"),
    ],
)
def test_deps_benchmarks_and_cargo_examples(path: str, expected: str) -> None:
    assert code_origin(path) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("packages/x/examples/app.ts", "docs_example"),
        ("libs/langgraph/_examples/graph.py", "docs_example"),
        ("src/Samples/Todo/Program.cs", "docs_example"),
        ("packages/ui/demos/Button.tsx", "docs_example"),
        ("components/button/demo/basic.tsx", "docs_example"),
        # An example project's own source set stays an example.
        ("lib/samples/hello/src/main/java/com/acme/App.java", "docs_example"),
        ("lib/examples/hello/src/main.rs", "docs_example"),
        ("crates/core/src/samples/run.rs", "production"),  # a module of the crate
        # A test in an example is a test.
        ("packages/x/examples/app.test.ts", "test"),
        # A JVM package named for samples is the application's own code.
        ("src/main/java/com/acme/samples/Ping.java", "production"),
        ("app/src/commonMain/kotlin/org/acme/demos/Ping.kt", "production"),
        # A singular name is as often the product's own.
        ("x/mlxrunner/sample/sample.go", "production"),
        ("homeassistant/components/demo/light.py", "production"),
        ("packages/x/example/app.ts", "production"),
        ("packages/x/demo/app.ts", "production"),
        # The folder's whole name, and never the file's.
        ("src/examples_registry/a.py", "production"),
        ("pkg/x/samples.go", "production"),
        ("components/button/demo.tsx", "production"),
        # An application's own demo mode, not a component library's demos.
        ("client/src/components/layout/demo/x.tsx", "production"),
    ],
)
def test_nested_example_folders(path: str, expected: str) -> None:
    assert code_origin(path) == expected
    assert path_origin(path.replace("/", "\\")) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        # Dotted .NET test and benchmark projects, at any depth.
        ("src/Quartz.Tests.Unit/TestAssemblySetup.cs", "test"),
        ("src/core/Akka.Streams.Tests.Performance/FlowThroughput.cs", "test"),
        ("src/Foo.Tests.Shared/Builders.cs", "test"),
        ("src/Quartz.Benchmark/Program.cs", "tooling"),
        ("src/Quartz.Benchmark.Competitors/Scheduler.cs", "tooling"),
        ("src/Foo.Benchmarks/ParseBench.cs", "tooling"),
        ("benchmarks/Foo/Program.cs", "tooling"),
        ("src/Foo.Benchmarks.Tests/ParseBenchTests.cs", "test"),  # test wins
        # Whole words after the first dot only.
        ("src/MassTransit.Testing/InMemoryTestHarness.cs", "production"),
        ("src/Foo.Benchmarking/Timer.cs", "production"),
        ("src/Foo.Contest/Entry.cs", "production"),
        ("src/Benchmark.Core/Runner.cs", "production"),
        ("src/Foo.Core/Scheduler.cs", "production"),
        # A lowercase dotted bundle keeps its classification.
        ("plugins/org.foo.benchmark.model/src/Model.java", "production"),
    ],
)
def test_dotted_dotnet_test_and_benchmark_projects(path: str, expected: str) -> None:
    assert code_origin(path) == expected


def _docs_site(tmp_path, folder: str, marker: str) -> None:
    (tmp_path / folder).mkdir(parents=True)
    (tmp_path / folder / marker).write_text("")


def test_docs_named_folder_with_a_site_config_is_docs(tmp_path) -> None:
    _docs_site(tmp_path, "documentation-website/Writerside", "writerside.cfg")
    _docs_site(tmp_path, "doc", "mkdocs.yml")
    _docs_site(tmp_path, "web/docs-site", "docusaurus.config.ts")
    snippet = "documentation-website/Writerside/snippets/dao/src/main/kotlin/Tables.kt"
    assert code_origin(snippet, repo_root=tmp_path) == "docs_example"
    assert code_origin("doc/gen.go", repo_root=tmp_path) == "docs_example"
    assert code_origin("web/docs-site/src/a.ts", repo_root=tmp_path) == "docs_example"
    # Without the repository root only the path rules apply.
    assert code_origin(snippet) == "production"


def test_docs_named_package_without_a_site_config_stays_production(tmp_path) -> None:
    (tmp_path / "doc").mkdir()
    (tmp_path / "doc" / "man_docs.go").write_text("package doc\n")
    (tmp_path / "documentation" / "api").mkdir(parents=True)
    (tmp_path / "documentation" / "api" / "handlers.go").write_text("")
    _docs_site(tmp_path, "doctor", "mkdocs.yml")  # not a docs name
    assert code_origin("doc/man_docs.go", repo_root=tmp_path) == "production"
    assert code_origin("documentation/api/handlers.go", repo_root=tmp_path) == "production"
    assert code_origin("doctor/check.py", repo_root=tmp_path) == "production"


@pytest.mark.parametrize(
    ("folder", "files", "path"),
    [
        ("doc-service/src", ("conf.py", "index.md"), "doc-service/src/conf.py"),
        ("doc_utils", ("conf.py", "index.rst"), "doc_utils/conf.py"),
        ("docs-api/app", ("conf.py", "_config.yml", "index.md"), "docs-api/app/conf.py"),
        ("doc", ("conf.py",), "doc/conf.py"),  # Sphinx needs its index beside conf.py
        ("doc", ("_config.yml",), "doc/site.py"),  # Jekyll needs _posts or _layouts
    ],
)
def test_generic_config_names_are_not_docs_site_evidence(tmp_path, folder, files, path) -> None:
    (tmp_path / folder).mkdir(parents=True)
    for name in files:
        (tmp_path / folder / name).write_text("")
    assert code_origin(path, repo_root=tmp_path) == "production"


def test_sphinx_and_jekyll_count_under_a_plain_doc_folder(tmp_path) -> None:
    _docs_site(tmp_path, "doc/source", "conf.py")
    (tmp_path / "doc" / "source" / "index.rst").write_text("")
    _docs_site(tmp_path, "documentation", "_config.yml")
    (tmp_path / "documentation" / "_layouts").mkdir()
    assert code_origin("doc/source/ext/roles.py", repo_root=tmp_path) == "docs_example"
    assert code_origin("documentation/plugins/x.rb", repo_root=tmp_path) == "docs_example"


_DART_PART = (
    "// Copyright 2020 The Flutter Authors.\n"
    "// Use of this source code is governed by a BSD-style license.\n"
    "\n"
    "// GENERATED CODE - DO NOT MODIFY BY HAND\n"
    "\n"
    "part of 'photo.dart';\n"
)


@pytest.mark.parametrize(
    "path",
    [
        "lib/src/photo.g.dart",
        "lib/models/user.freezed.dart",
        "lib/router/app_router.gr.dart",
        "test/api_test.mocks.dart",
        "lib/gen/assets.gen.dart",
    ],
)
def test_dart_codegen_outputs_are_generated_by_name(path: str) -> None:
    assert code_origin(path) == "generated"
    assert code_origin(path, _DART_PART) == "generated"
    assert is_vendored_or_generated_path(path)


def test_dart_injectable_config_stays_production() -> None:
    assert code_origin("lib/di/injection.config.dart") == "production"


def test_generated_banner_after_a_license() -> None:
    assert code_origin("lib/src/photo.dart", _DART_PART) == "generated"
    # Ingestion's skip rule still reads the first two lines only.
    assert not is_generated_header(_DART_PART)


@pytest.mark.parametrize(
    "line",
    [
        "// DO NOT MODIFY BY HAND: run tool/gen.dart",
        "/// Do not modify by hand; edit schema.yaml",
        "# Do not modify by hand without reading the runbook",
        "// Generated code: see docs",
        "// Generated code. See README",
    ],
)
def test_banner_like_prose_after_a_license_stays_production(line: str) -> None:
    text = f"// Copyright Acme.\n// Licensed MIT.\n{line}\nlibrary x;\n"
    assert code_origin("lib/src/x.dart", text) == "production"


def test_late_generated_comment_in_hand_written_dart_stays_production() -> None:
    text = (
        "// Copyright Acme.\n"
        "import 'package:flutter/widgets.dart';\n"
        "\n"
        "class Photo {\n"
        "  // GENERATED CODE - DO NOT MODIFY BY HAND lives in photo.g.dart\n"
        "}\n"
    )
    assert code_origin("lib/src/photo.dart", text) == "production"
    # "Generated code" as prose, not as the banner, past the first two lines.
    prose = (
        "// Copyright Acme.\n// Licensed MIT.\n"
        "// Generated code goes to lib/gen; edit the templates.\nlibrary x;\n"
    )
    assert code_origin("lib/src/x.dart", prose) == "production"


def test_minified_head_is_generated() -> None:
    blob = "!function(t,n){" + "a=1;" * 1100
    assert code_origin("chat/src/backendMain/resources/js/chat.js", blob) == "generated"
    assert code_origin("web/app.js", blob.encode()) == "generated"
    # A license line first does not hide the bundle.
    assert code_origin("web/app.js", "/*! lib v1.2 | MIT */\n" + blob) == "generated"
    # Without content the path alone decides.
    assert code_origin("chat/src/backendMain/resources/js/chat.js") == "production"


def test_minified_head_after_a_long_license_comment_is_generated() -> None:
    # Ace keeps its 25-line BSD text above the minified code.
    license_text = "/*\nCopyright (c) 2010, Ajax.org B.V.\n" + " * a license line\n" * 25 + "*/\n\n"
    blob = "(function(){" + "a=1;" * 700
    assert code_origin("front-end/editor/ace.js", license_text + blob) == "generated"
    two = "/*\n  Highlight.js 10.1.1\n  License: BSD-3-Clause\n*/\n// more\n"
    assert code_origin("front-end/js/highlight.js", two + blob) == "generated"
    # Hand-written code under the same comment stays.
    body = "export function f(a, b) {\n  return a + b;\n}\n" * 200
    assert code_origin("front-end/js/book.js", license_text + body) == "production"


def _gitattributes(root, text: str) -> None:
    (root / ".gitattributes").write_text(text, encoding="utf-8")


def test_linguist_attributes_decide_vendored_and_generated(tmp_path) -> None:
    _gitattributes(
        tmp_path,
        "* text=auto eol=lf\n"
        "# copied stemmers\n"
        "pkg/search/lunr-language/** linguist-vendored\n"
        "pkg/theme/js/** linguist-vendored\n"
        "pkg/theme/js/base.js linguist-vendored=false\n"
        "*.pb.go -linguist-generated\n"
        "api/schema.ts linguist-generated=true\n"
        "assets/ linguist-vendored\n",
    )
    root = tmp_path
    assert code_origin("pkg/search/lunr-language/lunr.fr.js", "x", repo_root=root) == "vendored"
    assert code_origin("pkg/theme/js/bootstrap.js", repo_root=root) == "vendored"
    # The later unset line wins for its file.
    assert code_origin("pkg/theme/js/base.js", repo_root=root) == "production"
    assert code_origin("api/schema.ts", repo_root=root) == "generated"
    # The repository's word beats the minified-content rule.
    minified = "!function(){" + "a=1;" * 1000
    assert code_origin("pkg/theme/js/x.min.js", minified, repo_root=root) == "vendored"
    # Unset keeps the name rule from calling it generated.
    assert code_origin("api/v1/user.pb.go", repo_root=root) == "production"
    # A trailing-slash pattern matches no file, as in git.
    assert code_origin("assets/app.js", repo_root=root) == "production"
    # Without the checkout, or with no attribute, the other rules decide.
    assert code_origin("pkg/search/lunr-language/lunr.fr.js") == "production"
    assert code_origin("pkg/app.py", repo_root=root) == "production"
    assert is_vendored_or_generated_path("pkg/theme/js/x.js", repo_root=root)
    assert not is_vendored_or_generated_path("pkg/theme/js/base.js", repo_root=root)


def test_linguist_pattern_on_a_directory_leaves_its_files_alone(tmp_path) -> None:
    _gitattributes(tmp_path, "frontend/* linguist-vendored\nlib/** linguist-vendored\n")
    assert code_origin("frontend/.eslintrc.js", repo_root=tmp_path) == "vendored"
    assert code_origin("frontend/src/App.vue", repo_root=tmp_path) == "production"
    assert code_origin("lib/a/b.js", repo_root=tmp_path) == "vendored"


def test_linguist_vendored_false_overrides_a_vendor_dir(tmp_path) -> None:
    _gitattributes(tmp_path, "vendor/acme/** linguist-vendored=false\n")
    assert code_origin("vendor/acme/lib.go", repo_root=tmp_path) == "production"
    assert code_origin("vendor/other/lib.go", repo_root=tmp_path) == "vendored"


_LUNR = (
    "/**\n"
    " * lunr - http://lunrjs.com - A bit like Solr, but much smaller and not as bright - 2.3.9\n"
    " * Copyright (C) 2020 Oliver Nightingale\n"
    " * @license MIT\n"
    " */\n\n;(function(){\n"
)


def test_script_titled_with_its_release_is_vendored_anywhere() -> None:
    path = "mkdocs/contrib/search/templates/search/lunr.js"
    assert code_origin(path, _LUNR, project="mkdocs") == "vendored"
    # The project's own release banner names the project.
    assert code_origin("src/lunr.js", _LUNR, project="lunr.js") == "production"
    # No @license tag, no release on the title, or a title naming another
    # file: the repository's own script.
    assert code_origin(path, _LUNR.replace("@license", "License:"), project="x") == "production"
    assert code_origin(path, _LUNR.replace(" - 2.3.9", ""), project="x") == "production"
    assert code_origin("src/search.js", _LUNR, project="x") == "production"
    # Unknown project: the rule does not run.
    assert code_origin(path, _LUNR) == "production"


def test_long_hand_written_js_stays_production() -> None:
    body = "export function f(a, b) {\n  return a + b;\n}\n" * 200
    assert code_origin("src/math.js", body) == "production"
    # A long line or two among ordinary code is not a bundle.
    long_line = "const TABLE = [" + "1, " * 600 + "];\n"
    assert code_origin("src/table.js", long_line + body) == "production"
    # A short one-line file is too little to judge.
    assert code_origin("src/one.js", "export const x = 1;" * 50) == "production"


@pytest.mark.parametrize(
    "text",
    [
        '(self["webpackChunkapp"] = self["webpackChunkapp"] || []).push([[179], {\n',
        "(self.webpackChunk_N_E=self.webpackChunk_N_E||[]).push([[888],{\n",
        '(window["webpackJsonp"] = window["webpackJsonp"] || []).push([[0], {\n',
        "/******/ (() => { // webpackBootstrap\n/******/ \tvar __webpack_modules__ = ({});\n"
        "/******/ \tfunction __webpack_require__(moduleId) {\n",
    ],
)
def test_webpack_chunks_and_runtime_are_generated(text: str) -> None:
    assert code_origin("static/js/main.4f1c2a.js", text) == "generated"


@pytest.mark.parametrize(
    "text",
    [
        "declare const __webpack_require__: (id: string) => unknown;\n",
        "if (typeof __webpack_require__ === 'function') {\n  load();\n}\n",
        "// Webpack names chunks webpackChunk<name> on self.\nconst key = 'webpackChunk' + name;\n",
    ],
)
def test_code_about_webpack_is_not_a_chunk(text: str) -> None:
    assert code_origin("src/loader.ts", text) == "production"


def test_a_bundle_whose_licenses_terser_moved_out_is_generated() -> None:
    # open-webui's swagger-ui bundle, reformatted onto short lines after the build.
    head = (
        "/*! For license information please see swagger-ui-bundle.js.LICENSE.txt */\n"
        "!(function webpackUniversalModuleDefinition(s, o) {\n"
        "\t'object' == typeof exports && 'object' == typeof module\n"
        "\t\t? (module.exports = o())\n"
    )
    assert (
        code_origin("backend/open_webui/static/swagger-ui/swagger-ui-bundle.js", head)
        == "generated"
    )
    # Only as the file's opening comment: code that mentions it, or another note, stays ours.
    assert code_origin("src/app.js", "const x = 1;\n" + head) == "production"
    assert (
        code_origin("src/app.js", "/*! For license information see LICENSE */\nrun();\n")
        == "production"
    )
    # Only a script or stylesheet: a C file under the same comment is not a bundle.
    banner = "/*! For license information please see app.js.LICENSE.txt */\n"
    assert code_origin("src/main.c", banner + "int main(void) { return 0; }\n") == "production"
    assert code_origin("dist/app.css", banner + ".a{color:red}\n") == "generated"
    assert code_origin("dist/app.js", "﻿" + banner + "run();\n") == "generated"


def test_cocoapods_target_support_files_are_generated() -> None:
    path = "ios/Pods/Target Support Files/Pods-Runner/Pods-Runner-dummy.m"
    assert code_origin(path) == "generated"
    assert is_vendored_or_generated_path(path)
    # Generated wins over the "Tests" target name the test classifier reads.
    assert code_origin("Pods/Target Support Files/Pods-AppTests/Pods-AppTests-dummy.m") == (
        "generated"
    )


def test_a_first_party_pods_package_stays_production() -> None:
    assert code_origin("internal/k8s/pods/watcher.go") == "production"
    assert code_origin("pods/support/files.go") == "production"


def test_a_nested_docs_root_counts_only_beside_its_site_config(tmp_path) -> None:
    _docs_site(tmp_path, "website", "docusaurus.config.js")
    (tmp_path / "website" / "docs").mkdir()
    (tmp_path / "app" / "docs").mkdir(parents=True)
    assert code_origin("website/docs/examples/a.ts", repo_root=tmp_path) == "docs_example"
    assert code_origin("app/docs/page.tsx", repo_root=tmp_path) == "production"
    assert code_origin("docs/guide/a.py", repo_root=tmp_path) == "docs_example"


def test_a_path_only_origin_reads_python_t_tree_as_tests() -> None:
    # celery's pytest smoke-test workers: ingestion (with the language) stores
    # them as tests, and a caller holding only the path now agrees.
    assert code_origin("t/smoke/workers/dev.py") == "test"
    assert code_origin("t/smoke/tasks.py") == "test"
    assert code_origin("t/basic.rb") == "production"


def _bank(root, problems: int = 4) -> None:
    """``backend/data``: per-problem JSON plus a solution in three languages."""
    for i in range(problems):
        item = root / "backend" / "data" / "problems" / f"p{i}"
        (item / "solutions").mkdir(parents=True)
        for n in range(12):
            (item / f"case{n}.json").write_text("{}")
        for name in ("python.py", "Solution.java", "go.go"):
            (item / "solutions" / name).write_text("")


def test_code_in_a_data_folder_of_mostly_data_in_several_languages_is_data(tmp_path) -> None:
    _bank(tmp_path)
    assert code_origin("backend/data/problems/p0/solutions/python.py", repo_root=tmp_path) == "data"
    assert code_origin("backend/data/problems/p1/solutions/go.go", repo_root=tmp_path) == "data"


def test_data_needs_the_folder_on_disk(tmp_path) -> None:
    _bank(tmp_path)
    assert code_origin("backend/data/problems/p0/solutions/python.py") == "production"


def test_a_data_folder_of_one_language_stays_production(tmp_path) -> None:
    # ``lib/data/*.ts`` beside JSON is an app's own data modules, imported as code.
    data = tmp_path / "frontend" / "lib" / "data"
    data.mkdir(parents=True)
    for i in range(12):
        (data / f"set{i}.json").write_text("{}")
    for name in ("index.ts", "loader.ts"):
        (data / name).write_text("")
    assert code_origin("frontend/lib/data/index.ts", repo_root=tmp_path) == "production"


def test_a_data_folder_mostly_of_code_stays_production(tmp_path) -> None:
    data = tmp_path / "app" / "data"
    data.mkdir(parents=True)
    for name in ("repo.py", "models.ts", "Store.java", "seed.json"):
        (data / name).write_text("")
    assert code_origin("app/data/repo.py", repo_root=tmp_path) == "production"


def test_a_test_under_a_data_folder_stays_a_test(tmp_path) -> None:
    _bank(tmp_path)
    for n in range(10):  # keep the folder a bank with the test file in it
        (tmp_path / "backend" / "data" / f"extra{n}.json").write_text("{}")
    (tmp_path / "backend" / "data" / "test_bank.py").write_text("")
    assert code_origin("backend/data/problems/p0/solutions/go.go", repo_root=tmp_path) == "data"
    assert code_origin("backend/data/test_bank.py", repo_root=tmp_path) == "test"


def test_unscored_origin_reads_the_generated_banner_from_the_checkout(tmp_path):
    rel = "packages/types/src/generated/http.ts"
    (tmp_path / rel).parent.mkdir(parents=True)
    (tmp_path / rel).write_text("// Generated from the OpenAPI schema. Do not edit.\nexport {};\n")
    assert unscored_origin(rel, tmp_path) == "generated"
    # No checkout to read: the path alone decides.
    assert unscored_origin(rel, None) == "production"
    assert unscored_origin("src/missing.ts", tmp_path) == "production"


def test_go_build_ignore_and_blank_import_tools_files_are_tooling() -> None:
    gen_union = "//go:build ignore\n\npackage main\n\nfunc main() {}\n"
    tidydeps = (
        "//go:build for_go_mod_tidy_only\n\n"
        "package deps\n\n"
        "import (\n"
        '\t_ "github.com/example/alpha"\n'
        '\t_ "github.com/example/beta" // pin tool\n'
        ")\n"
    )
    single_blank_import = (
        '//go:build tools\n\npackage tools\n\nimport _ "golang.org/x/tools/cmd/stringer"\n'
    )
    legacy_ignore = "// +build ignore\n\npackage main\n\nfunc main() {}\n"
    linux_code = "//go:build linux\n\npackage shape\n\nfunc Area() int { return 1 }\n"
    tools_with_func = (
        '//go:build tools\n\npackage tools\n\nimport _ "github.com/example/tool"\n\nfunc Run() {}\n'
    )
    unconstrained_blank_import = 'package deps\n\nimport _ "github.com/lib/pq"\n'

    assert code_origin("shape/gen_union.go", gen_union) == "tooling"
    assert code_origin("deps/tidydeps.go", tidydeps) == "tooling"
    assert code_origin("deps/single.go", single_blank_import) == "tooling"
    assert code_origin("shape/gen_legacy.go", legacy_ignore) == "tooling"
    assert code_origin("shape/area.go", linux_code) == "production"
    assert code_origin("pkg/tools_with_func.go", tools_with_func) == "production"
    assert code_origin("deps/driver.go", unconstrained_blank_import) == "production"


# -- Copies that name their source in the checkout ---------------------------

_MIT_TEXT = "Permission is hereby granted, free of charge, to any person obtaining a copy"
_AOSP = "/*\n * Copyright 2018 The Android Open Source Project\n *\n * Licensed under the Apache License\n */\n"


def _repo(root, files: dict[str, str]):
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


def _own(count: int, header: str = "", suffix: str = "java") -> dict[str, str]:
    return {f"src/own/File{i}.{suffix}": f"{header}class File{i} {{}}\n" for i in range(count)}


def _origin_in(root, path: str) -> str:
    return code_origin(path, (root / path).read_bytes(), project="acme", repo_root=root)


@pytest.mark.parametrize(
    "sentence",
    [
        "This is a copy of the `ItemTouchHelper` class from AndroidX.",
        "This source was originally taken from `com.vaadin:android-json`.",
        "Forked from https://github.com/splitwise/TokenAutoComplete.",
        "This is a vendored version of the webview_go project",
        "These header files are vendored from [mlx-c](https://github.com/ml-explore/mlx-c).",
        "This is a forked version of ESLint's CodePathAnalysis.",
    ],
)
def test_a_folder_whose_readme_says_it_is_a_copy_is_vendored(tmp_path, sentence: str) -> None:
    root = _repo(
        tmp_path,
        {"ui/touch/README.md": f"# Touch\n\n{sentence}\n", "ui/touch/src/A.java": "class A {}"},
    )
    assert _origin_in(root, "ui/touch/src/A.java") == "vendored"
    assert is_vendored_or_generated_path("ui/touch/src/A.java", repo_root=root)


@pytest.mark.parametrize(
    "sentence",
    [
        "Each attempt starts from a fresh copy of the source.",
        "Values are copied from the parent order.",
        "Run `cp` to make a copy of the settings file.",
        "The defaults are copied from production.",
        "This file is copied from common.py.",
        "This configuration is copied from the deployment guide.",
        "Copied from the old wiki page.",
        "This package was built from a fork of an alpha version of react-window.",
        "This is not a copy of the upstream parser.",
    ],
)
def test_a_readme_that_only_mentions_copying_stays_production(tmp_path, sentence: str) -> None:
    root = _repo(tmp_path, {"orders/README.md": sentence, "orders/A.java": "class A {}"})
    assert _origin_in(root, "orders/A.java") == "production"


def test_a_readme_naming_a_folder_of_this_repository_is_no_outside_copy(tmp_path) -> None:
    sentence = "These files are copied from `server/build/` in this monorepo."
    files = {"lib/assets/README.md": sentence, "lib/assets/hook.java": "class H {}"}
    root = _repo(tmp_path / "inside", {**files, "server/build/hook.java": "class H {}"})
    assert _origin_in(root, "lib/assets/hook.java") == "production"
    top = {"lib/b/README.md": "These files are copied from server/.", "lib/b/H.java": "class H {}"}
    assert _origin_in(_repo(root, top), "lib/b/H.java") == "production"
    outside = _repo(tmp_path / "outside", files)
    assert _origin_in(outside, "lib/assets/hook.java") == "vendored"


def test_the_root_readme_of_a_fork_says_nothing_about_its_files(tmp_path) -> None:
    root = _repo(
        tmp_path, {"README.md": "This is a fork of acme/base.", "src/A.java": "class A {}"}
    )
    assert _origin_in(root, "src/A.java") == "production"


@pytest.mark.parametrize(
    "notice",
    [
        "/* Copyright 2016 Acme Inc. Licensed under the Apache License */\n",
        "/*\n * Copyright 2021 Analytical Graphics, Inc. and/or its affiliates\n */\n",
        "/*\n * Copyright 2002-2019 the original author or authors.\n */\n",
        "/*\n * Copyright 2013 The Example Foundation\n */\n",
        "/*\n * Copyright 2013 The Android Open Source Project\n * Copyright 2024 Acme\n */\n",
        "// Permission is hereby granted, free of charge\n",
        "/*\n * Copyright 2013 The Android Open Source Project\n * Based on BottomSheet.\n */\n",
        "// Copyright 2021 The Prometheus Authors\npackage tsdb\n\n// Largely inspired from theirs.\n",
    ],
)
def test_contributor_company_and_shared_notices_stay_production(tmp_path, notice: str) -> None:
    root = _repo(
        tmp_path,
        {
            **_own(60),
            "LICENSE": "Copyright (c) 2020 Acme",
            "src/x/Thing.java": notice + "class T {}",
        },
    )
    assert _origin_in(root, "src/x/Thing.java") == "production"


def test_a_library_folder_with_foreign_notices_is_vendored(tmp_path) -> None:
    grant = "Redistribution and use in source and binary forms"
    theirs = f"/**\n * Copyright (c) 2014, FinancialForce.com, inc\n * {grant}\n */\n"
    colleague = "/**\n * Copyright (c) 2024, Jane Employee\n */\n"
    own = "/**\n * Copyright (c) 2013, Andrew Example\n */\n"
    root = _repo(
        tmp_path,
        {
            **_own(20, own, "cls"),
            "app/libs/common/classes/Query.cls": theirs + "public class Query {}",
            "app/libs/common/classes/Domain.cls": theirs + "public class Domain {}",
            "app/libs/common/classes/IDomain.cls": "public interface IDomain {}",
            "app/libs/shared/classes/Ours.cls": own + "public class Ours {}",
            "app/libs/billing/classes/Pricing.cls": colleague + "public class Pricing {}",
            "app/libs/mixed/classes/Theirs.cls": theirs + "public class Theirs {}",
            "app/libs/mixed/classes/Ours.cls": own + "public class Ours {}",
        },
    )
    assert _origin_in(root, "app/libs/common/classes/Query.cls") == "vendored"
    assert _origin_in(root, "app/libs/common/classes/IDomain.cls") == "vendored"
    assert _origin_in(root, "app/libs/shared/classes/Ours.cls") == "production"
    assert _origin_in(root, "app/libs/mixed/classes/Theirs.cls") == "production"
    assert _origin_in(root, "app/libs/mixed/classes/Ours.cls") == "production"
    assert _origin_in(root, "app/libs/billing/classes/Pricing.cls") == "production"


def test_the_owner_of_the_remote_is_no_stranger(tmp_path, monkeypatch) -> None:
    notice = "/*\n * Copyright 2018 Example Labs\n * Licensed under the Apache License\n */\n"
    path = "clients/libs/plugin/Output.java"
    files = {**_own(60), "LICENSE": "GNU AGPL", path: notice + "class O {}"}
    assert _origin_in(_repo(tmp_path / "a", files), path) == "vendored"
    monkeypatch.setattr("repowise.core.git_refs.remote_owner", lambda _root: "example")
    assert _origin_in(_repo(tmp_path / "b", files), path) == "production"


def test_a_singular_lib_is_the_repositorys_own_module(tmp_path) -> None:
    notice = f"/*\n * Copyright 2018 Someone\n * {_MIT_TEXT}\n */\n"
    path = "lib/src/main/java/com/a/Crash.java"
    root = _repo(tmp_path, {**_own(60), path: notice + "class Crash {}"})
    assert _origin_in(root, path) == "production"


def test_a_repository_that_lives_under_libs_is_not_a_shelf(tmp_path) -> None:
    header = "# Copyright 2015 Some Employer\n"
    root = _repo(tmp_path, {f"libs/gem/part{i}.rb": header + "x = 1\n" for i in range(5)})
    assert _origin_in(root, "libs/gem/part0.rb") == "production"


def test_a_preserved_one_line_banner_is_vendored_anywhere() -> None:
    banner = (
        "/*! @license DOMPurify 3.4.14 | (c) Cure53 | Released under the Apache license 2.0 */\n"
    )
    path = "src/Plugins/Forums/Content/js/purify.js"
    assert code_origin(path, banner + "(function () {})", project="acme") == "vendored"
    own = "/*! Acme Widgets 1.2.3 | (c) Acme | MIT license */\n"
    assert code_origin("src/widgets.js", own + "(function () {})", project="acme") == "production"


def test_wsdl2apex_output_below_a_license_is_generated() -> None:
    header = "/**\n * Copyright (c) 2012, Andrew Example\n */\n\n//Generated by wsdl2apex\n\n"
    path = "force-app/main/classes/MetadataService.cls"
    assert code_origin(path, header + "public class MetadataService {}") == "generated"
    prose = "// Wraps the class generated by wsdl2apex\n"
    assert code_origin(path, prose + "public class MetadataService {}") == "production"


def test_unminified_bundles_are_generated() -> None:
    esbuild = '"use strict";\nvar owl = (() => {\n  var __defProp = Object.defineProperty;\n'
    webpack = "/**\n * Copyright 2024 Someone\n */\n\n/******/ // The require scope\n"
    assert code_origin("web/static/lib/owl/owl.js", esbuild) == "generated"
    assert code_origin("web/viewer/viewer.js", webpack) == "generated"
    mention = 'const helper = "var __defProp = Object.defineProperty;";\n'
    assert code_origin("web/src/print.js", mention) == "production"
    docstring = '"""\nvar __defProp = Object.defineProperty;\n"""\n'
    assert code_origin("src/page.py", docstring) == "production"
    template = "const t = `\nvar __defProp = Object.defineProperty;\n`;\n"
    assert code_origin("web/src/template.js", template) == "production"
    template = "const t = `\n/******/ // The require scope\n`;\n"
    assert code_origin("web/src/template.js", template) == "production"


def test_a_workspace_packages_own_banner_stays_production() -> None:
    banner = "/*! SSO Widget 1.2.3 | Copyright Example Corp | MIT license */\n"
    assert code_origin("packages/sso/src/login.js", banner, project="acme") == "production"


def test_python_beside_robot_framework_suites_is_test(tmp_path) -> None:
    root = _repo(
        tmp_path,
        {
            "robot/Shop/tests/cart.robot": "*** Test Cases ***",
            "robot/Shop/resources/CartPageObject.py": "class Cart: ...",
            "robot/arm/resources/control.py": "def move(): ...",
            "robot/arm/models/arm.robot": "<robot/>",
            "robot/Shop/src/motor.py": "def move(): ...",
        },
    )
    assert _origin_in(root, "robot/Shop/resources/CartPageObject.py") == "test"
    assert _origin_in(root, "robot/arm/resources/control.py") == "production"
    assert _origin_in(root, "robot/Shop/src/motor.py") == "production"


@pytest.mark.parametrize(
    ("start", "pad", "end"),
    [
        ("# Copyright 2020", " " * 6, "!"),
        ("# Copyright 2024 Alice", " " * 6, "Example"),
        ("/*! Widget", " " * 6, "*/"),
        ("# Copyright ", "2020, ", "!"),
    ],
)
def test_a_padded_head_is_read_in_linear_time(tmp_path, start: str, pad: str, end: str) -> None:
    # A head is cut at 4 KB: the longer one just fits.
    assert_linear_growth(
        lambda head: code_origin("src/widget.js", head, project="acme", repo_root=tmp_path),
        start + pad * 165 + end,
        start + pad * 660 + end,
        reset=copied_code._notice.cache_clear,
    )


def test_an_embedded_nul_in_a_path_does_not_raise(tmp_path) -> None:
    assert code_origin("lib/foo\x00/bar.py", "x = 1", repo_root=tmp_path) == "production"
    assert code_origin("robot/a\x00/resources/b.py", "x = 1", repo_root=tmp_path) == "production"


def test_plugin_builds_and_anonymous_apex_are_tooling(tmp_path) -> None:
    settings = (
        "pluginManagement {\n"
        '    includeBuild("build-plugin")\n'
        '    includeBuild("gradle-plugin")\n'
        '    gradlePluginPortal() // includeBuild("old-plugin")\n'
        '    maven { url = uri("https://repo.example.com") }\n'
        '    repositories { google { content { includeGroup("a") } } }\n'
        "}\n"
        'includeBuild("components")\n'
    )
    source = "src/main/kotlin/Plugin.kt"
    root = _repo(
        tmp_path,
        {
            "settings.gradle.kts": settings,
            "gradle-plugin/build.gradle.kts": 'plugins { id("maven-publish") }',
            **{
                f"{d}/{source}": "class P"
                for d in ("build-plugin", "gradle-plugin", "old-plugin", "components")
            },
        },
    )
    origins = {
        d: _origin_in(root, f"{d}/{source}")
        for d in ("build-plugin", "gradle-plugin", "old-plugin", "components")
    }
    assert origins == {
        "build-plugin": "tooling",
        "gradle-plugin": "production",
        "old-plugin": "production",
        "components": "production",
    }
    assert code_origin("services/billing/buildSrc/src/main/kotlin/Deps.kt") == "tooling"
    assert code_origin("scripts-data/setup.apex") == "tooling"
    assert code_origin("force-app/main/classes/Setup.cls") == "production"


def test_a_documentation_build_module_with_its_pages_is_docs(tmp_path) -> None:
    source = "src/main/java/org/acme/docs/Example.java"
    root = _repo(
        tmp_path,
        {
            f"documentation/acme-docs/{source}": "class E {}",
            "documentation/acme-docs/src/docs/antora/modules/ROOT/pages/index.adoc": "= Docs",
            f"framework-docs/{source}": "class E {}",
            "framework-docs/antora.yml": "name: framework",
            "framework-docs/modules/ROOT/pages/index.adoc": "= Framework",
            f"Guide_Docs/{source}": "class E {}",
            "Guide_Docs/src/docs/index.md": "# Guide",
            f"guide_docs/{source}": "class E {}",
            "guide_docs/src/docs/index.md": "# Guide",
            f"openapi-docs/{source}": "class E {}",
            "openapi-docs/antora.yml": "name: api",
            "openapi-docs/src/docs/.keep": "",
            f"documentation/sdk/{source}": "class E {}",
            "documentation/sdk/src/docs/index.adoc": "= SDK",
            f"core/{source}": "class E {}",
            "core/src/docs/index.adoc": "= Core",
        },
    )
    assert _origin_in(root, f"documentation/acme-docs/{source}") == "docs_example"
    assert _origin_in(root, f"framework-docs/{source}") == "docs_example"
    assert _origin_in(root, f"guide_docs/{source}") == "docs_example"
    assert _origin_in(root, f"Guide_Docs/{source}") == "docs_example"
    # A module kept in documentation/ but not named for docs is a product of its own.
    assert _origin_in(root, f"documentation/sdk/{source}") == "production"
    # Named for docs with a site config but no pages: a module that serves API docs.
    assert _origin_in(root, f"openapi-docs/{source}") == "production"
    # Pages but not named for docs: the module ships.
    assert _origin_in(root, f"core/{source}") == "production"


def test_a_preserve_banner_under_resources_is_vendored() -> None:
    leaflet = (
        "/* @preserve\n"
        " * Leaflet 1.6.0+Detached: bd88f73, a JS library for interactive maps. http://leafletjs.com\n"
        " * (c) 2010-2019 Vladimir Agafonkin, (c) 2010-2011 CloudMade\n"
        " */\n\n(function (global, factory) {})\n"
    )
    path = "src/main/webapp/resources/leaflet/leaflet-src.js"
    assert code_origin(path, leaflet, project="cargotracker") == "vendored"
    own = "/* Copyright (c) 2024 Example. Cargo map widget. */\n$(function () {})\n"
    assert code_origin("src/main/webapp/resources/js/progress.js", own) == "production"
    assert code_origin(path, "\ufeff" + leaflet, project="cargotracker") == "vendored"
    kept = "/* @preserve Copyright (c) 2024 Example Corp. */\n$(function () {})\n"
    assert code_origin("src/main/webapp/resources/js/progress.js", kept) == "production"
    mention = "/* Mapping helpers, see @preserve notes below. (c) Example */\nvar a = 1\n"
    assert code_origin("src/main/webapp/resources/js/map.js", mention) == "production"


def test_a_license_link_counts_as_the_license_of_a_preserved_banner() -> None:
    select2 = (
        "/*! Select2 4.1.0-beta.1 | https://github.com/select2/select2/blob/master/LICENSE.md */\n"
    )
    path = "src/pretix/static/select2/i18n/ar.js"
    assert code_origin(path, select2 + "!function(){}();", project="pretix") == "vendored"
    own = "/*! Pretix 4.1.0 | https://github.com/pretix/pretix/blob/master/LICENSE */\n"
    assert code_origin("src/pretix/static/pretix.js", own, project="pretix") == "production"
    linked = "/* Billing v2.1 | https://github.com/acme/billing/blob/main/LICENSE */\n"
    assert code_origin("static/js/billing.js", linked, project="shop") == "production"
    page = "/*! Billing 2.0.1 | see https://example.org/license-check */\n"
    assert code_origin("static/js/billing.js", page, project="shop") == "production"
    unlicensed = "/*! Select2 4.1.0 | https://select2.org */\n"
    assert code_origin(path, unlicensed + "!function(){}();", project="pretix") == "production"


def test_a_file_that_licenses_itself_is_a_copied_library() -> None:
    notice = f"/*    MIT License\n    Copyright (c) 2017 TGASharpLib\n\n{_MIT_TEXT}\n*/\n"
    path = "source/Playnite/Common/TGASharpLib.cs"
    assert code_origin(path, notice + "using System;", project="playnite") == "vendored"
    # The project unknown, a file named for its folder or the repository, a holder
    # that is not the file, or no license text: the repository's own.
    assert code_origin(path, notice + "using System;") == "production"
    named = notice.replace("TGASharpLib", "Playnite")
    assert code_origin("source/Playnite/Playnite.cs", named, project="playnite") == "production"
    sdk = notice.replace("TGASharpLib", "PlayniteSdk")
    assert code_origin("source/Sdk/PlayniteSdk.cs", sdk, project="playnite") == "production"
    folder = notice.replace("TGASharpLib", "Parser")
    assert code_origin("src/Parser/Parser.cs", folder, project="app") == "production"
    person = notice.replace("TGASharpLib", "Jane Doe")
    assert code_origin(path, person + "using System;", project="playnite") == "production"
    mixed = notice.replace(
        "Copyright (c) 2017 TGASharpLib",
        "Portions Copyright (c) 2017 TGASharpLib\n    Copyright (c) 2024 Shop",
    )
    assert code_origin(path, mixed + "using System;", project="playnite") == "production"
    bare = "// Copyright (c) 2017 TGASharpLib\nusing System;"
    assert code_origin(path, bare, project="playnite") == "production"


def test_owes_a_test_exempts_infra_languages_like_dockerfile() -> None:
    from repowise.core.code_origin import owes_a_test, path_origin

    assert path_origin("Dockerfile") == "production"
    assert owes_a_test("Dockerfile") is False
    assert owes_a_test("deploy/Dockerfile") is False
    assert owes_a_test("src/app.py") is True
    assert owes_a_test("src/core.clj") is True
