"""The one answer to "is this path a test?" (#1103).

The corpus is the point of this file. Every row is a real layout, and adding an
ecosystem means adding rows here rather than writing a new predicate somewhere
and hoping a reviewer notices. The paths that opened #1103 - the five the twelve
implementations disagreed on - are marked inline.
"""

from __future__ import annotations

import pytest

from repowise.core.dotnet_test_projects import read_dotnet_test_projects
from repowise.core.js_test_roots import read_js_test_roots
from repowise.core.phpunit_roots import read_phpunit_roots
from repowise.core.pytest_roots import read_pytest_roots
from repowise.core.test_paths import (
    is_skippable_test_path,
    is_test_path,
    is_test_related_path,
    is_test_support_path,
    is_unambiguous_test_path,
    names_test_for,
    paired_test_names,
)

# (path, language or None, expected classification)
_CORPUS: tuple[tuple[str, str | None, str], ...] = (
    # pytest
    ("tests/test_thing.py", None, "test"),
    ("pkg/test_thing.py", None, "test"),
    ("tests/unit/health/test_engine.py", None, "test"),
    ("conftest.py", None, "support"),  # #1103: four said test, five said not
    ("tests/conftest.py", None, "support"),
    ("tests/factories/user.py", None, "support"),
    # a package marker carries no test itself, but it is not production code
    # either, and the tree it sits in settles it
    ("tests/unit/__init__.py", None, "test"),
    ("tests/fixtures/repo/vitest.config.mts", None, "support"),
    # django: a per-app suite module, which no prefix/suffix rule catches
    ("myapp/tests.py", None, "test"),
    ("tests/app/tests.py", None, "test"),  # #1103: five said test, four said not
    # go
    ("app/user_test.go", None, "test"),
    ("pkg/thing_test.go", None, "test"),
    # rust test-harness crates
    ("tests-build/src/lib.rs", None, "test"),
    ("tests-integration/src/lib.rs", None, "test"),
    # jest / vitest
    ("src/__tests__/x.js", None, "test"),
    ("src/components/Button.test.tsx", None, "test"),
    ("src/lib/parse.spec.ts", None, "test"),
    # the extensions #288 had to chase twice, covered here by the `.test.`
    # and `.spec.` infixes rather than by a suffix list
    ("src/foo.test.mts", None, "test"),
    ("src/foo.spec.cts", None, "test"),
    # the JSX-family spellings a React suite uses beside its component (#7123)
    ("src/components/Button.spec.tsx", None, "test"),
    ("src/components/Button.spec.jsx", None, "test"),
    ("src/components/Button.test.jsx", None, "test"),
    ("src/foo.mts", None, ""),
    # inside a JS-family `src` tree a `tests/` folder is a product feature unless
    # the file name or another test dir says otherwise; outside `src` it is a
    # suite, the way Mocha, AVA and `node --test` collect a whole folder
    ("packages/web/src/app/repos/[id]/tests/page.tsx", None, ""),
    ("packages/web/src/components/tests/tests-view.tsx", None, ""),
    ("src/components/tests/TestsView.vue", None, ""),
    ("Src/Tests/page.svelte", None, ""),
    ("packages/web/tests/page.tsx", None, "test"),
    ("src/components/tests/Button.test.tsx", None, "test"),
    ("src/__tests__/tests/helpers.ts", None, "test"),
    ("src/tests/__mocks__/api.ts", None, "support"),
    ("web/src/test/setup.ts", None, "test"),
    ("tests/foo.test.ts", None, "test"),
    ("tests/utils.ts", None, "test"),
    ("test/app.router.js", None, "test"),
    ("pkg/src/tests/helpers.py", None, "test"),
    # under a file-system router root a `test/` folder is a URL segment: the
    # file the router serves there is production, a test-named file or a
    # `__tests__/` there is still a test, and a `test/` above the root counts
    ("frontend/app/api/admin/email/templates/[id]/test/route.ts", None, ""),
    ("app/test/page.tsx", None, ""),
    ("src/app/(admin)/tests/[id]/layout.tsx", None, ""),
    ("app/routes/test/route.tsx", None, ""),
    ("app/routes/tests/index.tsx", None, ""),
    ("web/src/routes/test/+page.svelte", None, ""),
    ("src/routes/test/[slug]/+server.ts", None, ""),
    ("pages/test/index.vue", None, ""),
    ("pages/api/test/ping.ts", None, ""),
    ("src/pages/test/about.astro", None, ""),
    ("server/api/test/ping.post.ts", None, ""),
    ("server/routes/tests/health.ts", None, ""),
    ("pages/test/app/page.tsx", None, ""),
    ("app/test/page.mdx", None, ""),
    ("app/api/test/route.test.ts", None, "test"),
    ("app/api/test/__tests__/route.ts", None, "test"),
    ("pages/test/index.spec.ts", None, "test"),
    ("src/routes/test/+page.test.ts", None, "test"),
    ("app/test/helpers.ts", None, "test"),
    ("src/routes/test/helper.ts", None, "test"),
    ("app/tests/models.py", None, "test"),
    ("tests/app/page.tsx", None, "test"),
    ("test/next-app/app/test/page.tsx", None, "test"),
    ("e2e/pages/test/login.ts", None, "test"),
    # maven / gradle / kotlin multiplatform
    ("src/test/java/Foo.java", None, "test"),
    ("src/it/scala/FooSpec.scala", None, "test"),
    ("src/jvmTest/kotlin/A.kt", None, "test"),
    ("FooTest.java", None, "test"),
    ("src/main/java/Latest.java", None, ""),
    # .net sibling test projects
    ("Foo.Tests/Bar.cs", None, "test"),
    # PascalCase suite folders, one word with no separator (PowerToys)
    ("src/common/updating/UnitTests/UpdatingTests.cpp", None, "test"),
    ("src/modules/AdvancedPaste/AdvancedPaste.UnitTests/Mocks/Clipboard.cs", None, "support"),
    ("src/modules/peek/Peek.UITests/PeekFilePreviewTests.cs", None, "test"),
    ("src/modules/x/FuzzTests/fuzz.cpp", None, "test"),
    ("src/unitTests/parser.ts", None, "test"),
    # ...plural only, and only with the capital: singular names one thing
    ("src/ui/HitTest/hit.cpp", None, ""),
    ("src/contests/rules.py", None, ""),
    ("src/Latests/x.cs", None, ""),
    # gradle test fixtures and QA projects (elasticsearch)
    ("build-tools/src/testFixtures/java/org/x/Fixture.java", None, "support"),
    ("build-tools/src/testFixtures/java/org/x/Builder.java", None, "test"),
    ("x-pack/plugin/sql/qa/server/src/main/java/org/x/JdbcBase.java", None, "test"),
    ("qa/logging-spi/src/main/java/org/x/Spi.java", None, "test"),
    ("src/qa/answer.py", None, ""),  # a question-answering module
    ("app/qa/src/model.py", None, ""),  # qa is the project itself
    ("gradle/internal/testfixtures/DeployPlugin.java", None, ""),
    ("src/testfixtures/pkg/mod.py", None, ""),  # the Python testfixtures library
    ("packages/qa/cli/src/main.ts", None, ""),  # shipped QA tooling
    ("src/qa/tools/src/x.py", None, ""),
    ("qa/tools/src/report.py", None, ""),
    ("docs/qa/guide/src/x.md", None, ""),
    # rspec: `spec/` is RSpec for ruby and a specification folder otherwise
    ("spec/models/user_spec.rb", None, "test"),  # #1103: one of nine said test
    ("spec/models/user.rb", "ruby", "test"),
    # ...and a path-only caller reads the language off the extension
    ("spec/models/user.rb", None, "test"),
    ("spec/models/user.py", None, ""),
    ("spec/openapi/users.yaml", None, ""),
    ("spec/support/helper.rb", None, "support"),
    # perl-style t/: `t/` is a test tree for python whatever the filename
    # (celery layout), and needs a test-shaped filename otherwise — same
    # ambiguous-token mechanism as `spec/` above (#2962)
    ("t/unit/app/test_app.py", "python", "test"),
    ("t/unit/conftest.py", "python", "support"),
    ("t/unit/tasks/task_config.py", "python", "test"),
    ("t/integration/tasks.py", "python", "test"),
    ("t/smoke/tasks.py", "python", "test"),
    ("t/unit/contrib/proj/foo/tasks.py", "python", "test"),
    # ...without a language the extension names it (path-only callers such
    # as ``path_origin`` agree with ingestion: celery's smoke-test workers)
    ("t/unit/app/test_app.py", None, "test"),
    ("t/unit/tasks/task_config.py", None, "test"),
    ("t/smoke/workers/dev.py", None, "test"),
    # ...and for another language only a corroborating filename counts
    ("t/basic.rb", None, ""),
    ("t/unit/helper.go", None, ""),
    # ...except Perl, whose prove convention makes t/ test material whatever
    # the name, helpers in t/lib included
    ("t/basic.t", None, "test"),
    ("t/basic.pl", None, "test"),
    ("t/lib/Helper.pm", None, "test"),
    # ...and a `.t` file is a prove test wherever it sits
    ("xt/author.t", None, "test"),
    ("basic.t", "perl", "test"),
    # ...and a tcltest `.test` file is a test wherever it sits
    ("parser.test", "tcl", "test"),
    ("generic/parser.test", None, ""),
    ("lib/api.test", None, ""),
    ("data/input.test", None, ""),
    ("generic/parser.test", "tcl", "test"),
    ("llvm/test/x.test", None, "test"),
    # ...a non-source file under t/ stays as it is without corroboration
    ("t/data/expected.json", None, ""),
    ("t/assets/image.png", None, ""),
    # ...and a bare `t` that is not a directory segment stays production
    ("src/t.py", None, ""),
    ("src/t.py", "python", ""),
    ("latest/x.py", None, ""),
    ("contest/x.py", None, ""),
    # e2e suites
    ("e2e/login.ts", None, "test"),
    ("apps/console/e2e/helpers/hydration.ts", "typescript", "support"),
    ("apps/console/e2e/fixtures.ts", "typescript", "support"),
    ("apps/console/e2e/specs/login.spec.ts", "typescript", "test"),
    # ...and the `.e2e.` infix beside `.test.`/`.spec.`, suites and their helpers
    ("src/gateway/gateway.e2e.ts", None, "test"),
    ("src/gateway/test-helpers.e2e.ts", None, "test"),
    ("apps/desktop/tsconfig.e2e.json", None, ""),
    ("src/harness/e2e_utils.py", None, ""),
    # one-word suite directories (gcc, flask before 0.11)
    ("flask/testsuite/basic.py", None, "test"),
    ("gcc/testsuite/gcc.dg/pr123.c", None, "test"),
    # one-word integration suite directory (jbang, Apache Karaf)
    ("itests/integrations/main.java", None, "test"),
    ("itests/RootOne.java", "java", "test"),
    # tsd's default type-test directory, whatever the file is named
    ("test-d/hooks.ts", None, "test"),
    ("packages/client/test-d/options.tsx", None, "test"),
    ("src/latest-d/api.ts", None, ""),
    ("src/test-data-d/api.ts", None, ""),
    # production code that merely contains the word: the unanchored
    # `test[s_/]` substring rule classified the first three as tests
    ("src/latest/api.py", None, ""),  # #1103 finding 1
    ("protest/main.py", None, ""),  # #1103 finding 1
    ("src/contest/rules.py", None, ""),
    ("lib/contest.py", None, ""),
    ("src/testing/helpers.py", None, ""),
    ("src/testing_utils.py", None, ""),
    # the same word mid-stem, which is how the MCP tools' `test_` substring
    # token demoted this repo's own source in search results
    ("src/analysis/missing_test_signal.py", None, ""),
    ("src/ingestion/pytest_hints.py", None, ""),
    ("alembic/versions/0036_test_coverage.py", None, ""),
    ("src/manifest/loader.py", None, ""),
    ("src/helpers/fmt.py", None, ""),
    ("src/fixtures/data.py", None, ""),
    # #1103 finding 6: golden data and the dunder fixture dir, which the
    # scaffolding tokens missed because those only count inside a test tree.
    # Support rather than test - a golden file is what a test reads - so the
    # union counts them while search still surfaces them by name.
    ("testdata/golden.json", None, "support"),
    ("pkg/parser/testdata/valid/input.go", None, "support"),
    ("src/__fixtures__/x.ts", None, "support"),
    # jscodeshift stores codemod input/expected output beside the source tree.
    (
        "packages/codemods/src/v5/remove-overloads/__testfixtures__/default-import.input.tsx",
        None,
        "support",
    ),
    ("__testfixtures__/default-import.output.tsx", None, "support"),
    ("src/transforms/__testfixtures__/nested/input.js", None, "support"),
    ("src\\transforms\\__testfixtures__\\input.js", None, "support"),
    ("src/transforms/__testfixtures__/transform.test.ts", None, "test"),
    ("src/testfixtures/transform.ts", None, ""),
    ("src/__testfixtures__extra/transform.ts", None, ""),
    ("src/transforms/__testfixtures__.ts", None, ""),
    # Semgrep reads a repository's rules from .semgrep/; source files there are
    # the targets `semgrep --test` checks each rule against.
    (".semgrep/authz.py", None, "support"),
    ("tools/.semgrep/rules/no-eval.ts", None, "support"),
    ("semgrep/authz.py", None, ""),
    # a test-shaped filename still wins over the directory
    ("testdata/build_test.go", None, "test"),
    # and the same finding's third path stays production code on purpose: bare
    # `fixtures` is an ordinary word that names real product directories, so it
    # still needs a test tree around it
    ("fixtures/data.yml", None, ""),
    ("app/fixtures/premier_league.py", None, ""),
    ("src/fixtures.ts", None, ""),
    ("src/fixtures.ts", "typescript", ""),
    ("src/fixtures.py", None, ""),
    ("src/fixtures.py", "python", ""),
    ("lib/fixtures.go", None, ""),
    ("src/testdata_loader.py", None, ""),
    ("tests/testdata/golden.json", None, "support"),
    # compound directory names: a segment's words split on - _ . and its last
    # word, the head of the compound, says what the directory holds
    ("e2e-tests/pages/login.ts", None, "test"),
    ("e2e-tests/playwright.config.ts", None, "test"),
    ("integration_test/driver.dart", None, "test"),  # flutter
    ("mylib/mylib_tests/core/__init__.py", None, "test"),
    ("extensions/api-tests/package.json", None, "test"),
    ("extensions/api-tests/workspace/image.png", None, "test"),
    ("apps/client-e2e/src/app.cy.ts", None, "test"),
    ("apps/client-e2e/src/support/commands.ts", None, "support"),
    ("mylib/unit.tests/run.py", None, "test"),
    # `test suite(s)` names a suite of tests when it is a build module with its
    # own `src` root: a Gradle module of shared test classes, serde's no_std check
    ("server/server-test-suites/jvm/src/io/x/suites/EngineStressSuite.kt", None, "test"),
    ("server/server-test-suites/common/src/io/x/suites/Utils.kt", None, "test"),
    ("server/x-test-suites/src/main/kotlin/io/x/ContentSuite.kt", None, "test"),
    ("test_suite/no_std/src/main.rs", None, "test"),
    # ...and not as a product feature folder or a docs page set
    ("src/api/test-suites/route.ts", None, ""),
    ("apps/web/src/features/test-suite/List.tsx", None, ""),
    ("docs/test-suites/overview.md", None, ""),
    ("conformance/test-suite/run.py", None, ""),
    # a folder of test projects named for the kind of test, as a build module:
    # spring-boot's smoke-test sample apps
    ("smoke-test/spring-boot-smoke-test-jetty/src/main/java/smoketest/jetty/App.java", None, "test"),
    ("integration-test/app-it/src/main/java/x/Stub.java", None, "test"),
    ("smoke-test/app/src/main/resources/application.properties", None, "test"),
    # ...only with the JVM project shape below it, and not as a compound or a
    # published starter
    ("tools/smoke-test/run.py", None, ""),
    ("packages/smoke-test/src/cli.ts", None, ""),
    ("integration-test/src/lib.rs", None, ""),
    ("assets_smoke_test/src/main.rs", None, ""),
    ("starter/spring-boot-starter-integration-test/src/main/java/x/A.java", None, ""),
    # a Gradle source set spelt with a separator, as `src/integrationTest` is
    ("config/src/integration-test/java/x/LdapConfigs.java", None, "test"),
    ("app/src/functional-test/kotlin/x/Flow.kt", None, "test"),
    # ...only above a JVM source root, so a product folder under src stays
    ("src/ab-test/index.ts", None, ""),
    ("src/smoke-test/index.ts", None, ""),
    ("web/src/landing-test/resources/logo.svg", None, ""),
    # ...so a word that merely contains a test token, or a compound that is
    # *about* testing, is not a test tree
    ("src/latest-release/api.py", None, ""),
    ("contest_results/main.py", None, ""),
    ("docs/test-api/class-test.md", None, ""),
    ("docs/test-tools/index.md", None, ""),
    ("src/generators/e2e-project/index.ts", None, ""),
    ("apps/office-suite/src/main.ts", None, ""),
    ("packages/test-suite-runner/index.js", None, ""),
    ("server/server-test-host/src/io/x/TestEngine.kt", None, ""),
    # singular `test` heads a compound naming one thing - a generator, an
    # executor, a package, an example project - in either spelling
    ("src/generators/component-test/index.ts", None, ""),
    ("src/executors/unit-test/schema.json", None, ""),
    ("packages/runner-test/cli.js", None, ""),
    ("examples/assets_smoke_test/setup.py", None, ""),
    ("third_party/packages/svg_test/lib/src/finders.dart", None, ""),
    ("example/integration_test/app_test.dart", None, "test"),
    # a library for writing tests is that library's production code
    ("packages/testing-library/src/index.ts", None, ""),
    ("src/testing_library/render.py", None, ""),
    # #3244: but a helper directory named for tests holds what only tests
    # import, wherever it sits, read on its words run together like `testdata`
    ("ui/src/test-helpers/load-styles.ts", None, "support"),
    ("src/test_helpers/x.py", None, "support"),
    ("src/testhelpers/x.ts", None, "support"),
    ("src/test-utils/render.ts", None, "support"),
    ("src/test_utils/x.py", None, "support"),
    ("internal/testutils/x.go", None, "support"),
    ("pkg/testutil/x.go", None, "support"),
    ("src/test-support/x.ts", None, "support"),
    ("src/test_support/x.rb", None, "support"),
    ("tests/test-utils/x.ts", None, "support"),
    # a test-shaped filename inside one is still a test
    ("ui/src/test-helpers/foo.test.ts", None, "test"),
    ("pkg/testutil/x_test.go", None, "test"),
    # the bare words still need a test tree, and `testing` names shipped packages
    ("src/helpers/x.ts", None, ""),
    ("src/support/x.ts", None, ""),
    ("src/utils/x.ts", None, ""),
    ("tests/helpers/x.ts", None, "support"),
    ("src/testing/x.py", None, ""),
    ("src/latest-utils/x.py", None, ""),
    # a helper directory that is a package root ships (preact's `test-utils/`);
    # path-only, its own manifest is the evidence
    ("test-utils/package.json", None, ""),
    # a JVM module of shared test helpers
    ("orders-test-utilities/src/main/java/a/OrderFactory.java", None, "support"),
    ("libs/orders-test-support/src/main/kotlin/a/Orders.kt", None, "support"),
    ("orders-utilities/src/main/java/a/OrderFactory.java", None, ""),
    ("packages/react-test-utils/src/render.ts", None, ""),
    ("orders-test-utils/src/prod/java/a/Main.java", None, ""),
    ("pkg/testutil/go.mod", None, ""),
    # `test-data` / `test_data` are golden data, the same as Go's `testdata`
    ("test-data/users.json", None, "support"),
    ("pkg/test_data/input.csv", None, "support"),
    ("tests/test-data/expected.yaml", None, "support"),
    # `spec` still needs corroboration when it heads a compound
    ("openapi-specs/users.yaml", None, ""),
    ("acceptance-specs/users.rb", "ruby", "test"),
    # filename rules are source rules: configuration that shares the word is
    # not a test
    ("tsconfig.test.json", None, ""),
    ("packages/app/tsconfig.spec.json", None, ""),
    ("config/app.test.yaml", None, ""),
    ("resources/rpm/app.spec.template", None, ""),
    ("src/generators/files/__name__.spec.ts__tmpl__", None, ""),
    ("conf/app_template/tests.py-tpl", None, ""),
    # ...except snapshot output, which Jest/Vitest's `__snapshots__` owns
    ("src/components/__snapshots__/Button.test.tsx.snap", None, "support"),
    # tsd / vitest type tests
    ("src/types/index.test-d.ts", None, "test"),
    # vitest suite modules a `.test.ts` file registers
    ("src/gateway/server.auth.default-token.suite.ts", None, "test"),
    ("src/gateway/suite.ts", None, ""),
    # infixes apply to every source extension (no per-extension infix rule), so a
    # benchmark.js suite reads as test: a known false positive, accepted
    ("bench/array.suite.js", None, "test"),
    # a bare `test`/`tests` stem is a suite in Python and Rust only; `test.ts` in an
    # examples folder is an example, and `scripts/test.sh` runs the suite
    ("examples/basic/src/test.ts", None, ""),
    ("src/common/test.ts", None, ""),
    ("scripts/test.sh", None, ""),
    ("examples/basic/tests/test.ts", None, "test"),
    ("scripts/test.py", None, "test"),
    ("crates/ide/src/tests.rs", None, "test"),
    # a Rust unit-test module in its own file, a name no other language uses for one
    ("src/storage/accounts_tests.rs", None, "test"),
    ("src/storage/contests.rs", None, ""),
    ("app/load_tests.py", None, ""),
    ("lib/plug/test.ex", None, ""),
    # repository metadata is never test material, whatever it is named
    (".github/workflows/ci.test.yml", None, ""),
    (".github/workflows/tests.yml", None, ""),
    (".github/skills/unit-tests/SKILL.md", None, ""),
    (".github/workflows/data/test_settings.py.tpl", None, ""),
    # ...but a test of an action's own script is still a test
    (".github/actions/notify/notify.test.mjs", None, "test"),
    # Support directories count anywhere, .github included.
    (".github/test-data/expected.json", None, "support"),
    (".github/actions/notify/__snapshots__/Button.snap", None, "support"),
    # C/C++ helpers shared by tests (abseil, leveldb)
    ("absl/strings/cord_test_helpers.h", None, "test"),
    ("absl/random/internal/distribution_test_util.cc", None, "test"),
    ("absl/log/log_basic_test_impl.inc", None, "test"),
    ("util/env_posix_test_helper.h", None, "test"),
    ("absl/strings/str_cat.h", None, ""),
    ("crates/searcher/src/searcher/util.rs", None, ""),
    # #2662: Jest manual mocks live in a root `__mocks__/` beside node_modules or
    # beside the mocked module, never in a test tree, so the dunder dir counts
    # wherever it sits, like `__fixtures__`. Bare `mocks` stays tree-gated: this
    # repo's analysis/health/mocks/ and ktor-client-mock are product code.
    ("__mocks__/axios.js", None, "support"),
    ("src/__mocks__/api.ts", None, "support"),
    ("src/__mocks__/api.test.ts", None, "test"),  # a test-shaped name still wins
    ("src/mocks/handlers.ts", None, ""),
    ("packages/core/src/repowise/core/analysis/health/mocks/lexicon.py", None, ""),
    ("ktor-client-mock/common/src/io/ktor/client/engine/mock/MockEngine.kt", None, ""),
    # #2662: .NET test projects are also named Foo.UnitTests, Foo.IntegrationTests
    # and Foo.FuzzTests (PowerToys). A shipped Foo.Testing library is not one, and a
    # scaffolding dir inside a test project is support, as under tests/.
    ("Settings.UI.UnitTests/ViewModelTests/General.cs", None, "test"),
    ("Hosts.FuzzTests/Fuzz.cs", None, "test"),
    ("Foo.IntegrationTests/Sql/Db.cs", None, "test"),
    ("Foo.IntegrationTests/Helpers/Db.cs", None, "support"),
    ("src/Polly.Testing/ResiliencePipelineExtensions.cs", None, ""),
    # A dotted .NET project name with a test word that is not last is a test
    # project too (Quartz, Akka.NET). The word must match a declared suffix
    # exactly and in case: a shipped Foo.Testing library, Foo.Contest and
    # Foo.Attestation stay production, and singular Foo.Test.* does as Foo.Test/
    # does. A lowercase dotted folder (a host name) reads only by its last word.
    ("src/Quartz.Tests.Unit/TestAssemblySetup.cs", None, "test"),
    ("src/Quartz.Tests.Integration/Impl/AdoJobStore/JobStoreTest.cs", None, "test"),
    ("src/Quartz.Tests.Integration/Impl/AdoJobStore/DbSchema.cs", None, "test"),
    ("src/core/Akka.Tests.Performance/Dispatch/Throughput.cs", None, "test"),
    ("src/core/Akka.Streams.Tests.Performance/FlowThroughput.cs", None, "test"),
    ("src/Foo.Tests.Shared/Builders.cs", None, "test"),
    ("src/Foo.UnitTests.Common/Clock.cs", None, "test"),
    ("src/Foo.Specs.Steps/Login.cs", None, "test"),
    ("src/MassTransit.Testing/InMemoryTestHarness.cs", None, ""),
    ("src/MassTransit.Testing.Shared/Harness.cs", None, ""),
    ("src/Foo.Contest/Entry.cs", None, ""),
    ("src/Foo.Attestation/Verify.cs", None, ""),
    ("src/Foo.Test.Data/Row.cs", None, ""),
    ("src/Foo.tests.Shared/Row.cs", None, ""),
    ("Tests.Shared/Row.cs", None, ""),
    ("hosts/api.tests.example.com/handler.go", None, ""),
    # A name ending in "test" and a scaffolding word is the support for some
    # module's tests, wherever it sits (openclaw keeps them beside the module).
    ("extensions/telegram/src/bot.create-telegram-bot.test-harness.ts", None, "support"),
    ("scripts/test-projects.test-support.mjs", None, "support"),
    ("extensions/feishu/src/card-test-helpers.ts", None, "support"),
    ("src/media-understanding/runner.test-mocks.ts", None, "support"),
    ("extensions/comfy/test-helpers.ts", None, "support"),
    ("src/cron/isolated-agent.test-setup.ts", None, "support"),
    # #3269: a module's own ``.test-*`` companion, beside it in src/.
    ("src/foo.test-support.ts", None, "support"),
    ("src/foo.test-helpers.ts", None, "support"),
    ("src/foo.test-utils.ts", None, "support"),
    ("src/foo.test-utils.js", None, "support"),
    ("src/test-supporter.ts", None, ""),
    # ``test-utils`` is a published entry in React and Preact; ``setup`` alone
    # is a build script or an app's bootstrap.
    ("src/test-utils.ts", None, ""),
    ("packages/react-dom/test-utils.js", None, ""),
    ("compat/test-utils.mjs", None, ""),
    ("setup.py", None, ""),
    ("src/setup.ts", None, ""),
    ("tests/unit/cli/test_helpers.py", None, "test"),  # a test name stays a test
    ("src/foo.test-d.ts", None, "test"),  # a type test, not a scaffolding word
    ("docs/test-helpers.md", None, ""),  # filename rules are source rules
    ("src/logging/diagnostic-support-bundle.ts", None, ""),
)


@pytest.mark.parametrize(("path", "language", "expected"), _CORPUS, ids=lambda v: str(v))
def test_corpus(path: str, language: str | None, expected: str) -> None:
    actual = (
        "test"
        if is_test_path(path, language)
        else "support"
        if is_test_support_path(path, language)
        else ""
    )
    assert actual == expected, f"{path} (language={language}) classified {actual!r}"


@pytest.mark.parametrize(("path", "language", "expected"), _CORPUS, ids=lambda v: str(v))
def test_test_and_support_are_never_both_true(
    path: str, language: str | None, expected: str
) -> None:
    """The two questions partition test material; the copies they replace did not."""
    assert not (is_test_path(path, language) and is_test_support_path(path, language))


@pytest.mark.parametrize(("path", "language", "expected"), _CORPUS, ids=lambda v: str(v))
def test_related_is_the_union(path: str, language: str | None, expected: str) -> None:
    assert is_test_related_path(path, language) is (expected != "")


def test_a_test_helper_directory_that_is_a_package_root_stays_production() -> None:
    """#3244: preact's ``test-utils/`` is a package published as
    ``preact/test-utils``. Only the caller knows the directory holds a manifest,
    so it says so through *package_root*; path-only callers read it as support."""
    roots = {"test-utils"}.__contains__
    assert not is_test_related_path("test-utils/src/index.js", package_root=roots)
    assert is_test_support_path("test-utils/src/index.js")
    # Only the helper directory is asked about, so a package root elsewhere on
    # the path does not rescue it, and a test file in a shipped package is a test.
    assert is_test_support_path("src/test-utils/x.ts", package_root={"src"}.__contains__)
    assert is_test_path("test-utils/test/index.test.js", package_root=roots)
    # Golden data is not a package even beside a manifest (Go fixture modules).
    assert is_test_support_path("testdata/mod/x.go", package_root=lambda _d: True)


def test_a_published_tests_crate_stays_production() -> None:
    """A published crate whose name starts with tests stays production."""
    published_roots = {"tests-published"}.__contains__
    assert not is_test_related_path("tests-published/src/lib.rs", package_root=published_roots)
    assert not is_test_path("tests-published/src/lib.rs", package_root=published_roots)
    assert is_test_path("tests-published/tests/macros.rs", package_root=published_roots)
    assert is_test_path("tests-build/src/lib.rs")
    assert is_test_path("tests-integration/src/lib.rs")


@pytest.mark.parametrize("path", ["", ".", "/"])
def test_degenerate_paths_are_not_tests(path: str) -> None:
    assert not is_test_related_path(path)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/x.py", True),
        ("src/__mocks__/api.ts", True),
        ("packages/web/src/components/tests/tests-view.tsx", False),
        ("pkg/src/tests/helpers.py", True),
        ("app/api/email/[id]/test/route.ts", False),
        ("app/test/helpers.ts", True),
        ("pkg/tests/helpers/db.py", True),
        ("packages/core/src/pkg/core/test_selection.py", False),
        ("src/bot.test-harness.ts", False),
        (".github/workflows/tests/run.py", False),
        ("x.py", False),
    ],
)
def test_in_test_tree_reads_directories_only(path: str, expected: bool) -> None:
    from repowise.core.test_paths import in_test_tree

    assert in_test_tree(path) is expected


def test_windows_separators_match_posix() -> None:
    """Callers pass repo-relative paths from both a walk and a database row."""
    assert is_test_path("tests\\unit\\test_engine.py")
    assert is_test_support_path("tests\\conftest.py")
    assert not is_test_related_path("src\\latest\\api.py")


def test_case_sensitive_rules_stay_case_sensitive() -> None:
    """``FooTest.java`` is a test; ``latest.java`` and bare ``Test.java`` are not.

    The camel rule needs a lowercase boundary before the suffix, which is what
    keeps every word ending in "test" out.
    """
    assert is_test_path("src/FooTest.java")
    assert not is_test_path("src/latest.java")
    assert not is_test_path("src/Test.java")


def test_camel_prefix_rule_mirrors_the_suffix_rule() -> None:
    """``TestKeymap.dpr`` is a test (Pascal's camel-boundary prefix
    convention); ``Testing.dpr`` and bare ``Test.dpr`` are not.

    The prefix rule needs an uppercase boundary right after "Test", the
    mirror of the suffix rule's lowercase-boundary requirement.
    """
    assert is_test_path("src/tools/TestKeymap.dpr", "pascal")
    assert not is_test_path("src/tools/Testing.dpr", "pascal")
    assert not is_test_path("src/tools/Test.dpr", "pascal")
    # Case-sensitive and scoped to Pascal's own extensions -- a bare
    # lowercase-boundary word never matches, and the convention doesn't
    # leak onto an unrelated extension.
    assert not is_test_path("src/testkeymap.dpr", "pascal")
    assert not is_test_path("src/TestKeymap.txt", "pascal")


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/unit/test_engine.py", True),
        ("tests/conftest.py", True),
        ("packages/ui/__tests__/table.test.tsx", True),
        ("src/test/java/FooTest.java", True),
        ("pkg/server/handler_test.go", True),
        # Named like tests, but production modules inside a source tree.
        ("packages/core/src/repowise/core/test_paths.py", False),
        ("packages/core/src/repowise/core/analysis/test_impact.py", False),
        ("packages/core/src/repowise/core/distill/filters/test_output.py", False),
        ("src/app/lib/format.test.ts", False),
        ("src/app/lib/format.py", False),
    ],
)
def test_unambiguous_test_paths_need_more_than_a_test_shaped_name_under_src(
    path: str, expected: bool
) -> None:
    assert is_unambiguous_test_path(path) is expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/api/openapi.yaml", True),
        ("Foo.Tests/Clients/Orders.cs", True),
        ("src/api/client.test.ts", True),
        ("src/__mocks__/api.ts", True),
        ("pkg/server/handler_test.go", True),
        # Storybook and Cypress scaffolding, wherever it sits (#4613)
        ("src/Button.stories.tsx", True),
        ("src/Checkout.story.js", True),
        (".storybook/preview.ts", True),
        ("cypress/support/commands.ts", True),
        ("cypress/fixtures/user.json", True),
        # non-source files need a named test tree
        ("Foo.Specs/openapi.yaml", False),
        ("spec/support/openapi.yaml", False),
        ("testdata/openapi.yaml", False),
        # a PascalCase suite folder alone, or a Python test name under src
        ("LoadTests/Runner.cs", False),
        ("src/api/test_routes.py", False),
        ("src/app/main.ts", False),
        # bare stories.ts is an ordinary module name; the dot qualifier is what marks a story
        ("src/stories.ts", False),
        ("src/storybook/page.tsx", False),
        ("src/story-book/page.tsx", False),
        ("src/Button.design-stories.tsx", False),
        ("src/Button.stories.json", False),
    ],
)
def test_skippable_test_paths_never_drop_a_possible_contract(path: str, expected: bool) -> None:
    assert is_skippable_test_path(path) is expected


_ROOTS = read_pytest_roots(
    [("pyproject.toml", '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')]
)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        # production modules named for what they do, outside testpaths
        ("packages/core/src/repowise/core/test_paths.py", ""),
        ("packages/core/src/repowise/core/analysis/test_selection.py", ""),
        ("mytool/cli/approvals_test.py", ""),
        # a test directory still settles it, inside testpaths or not
        ("tests/unit/test_engine.py", "test"),
        ("packages/ui/tests/test_a.py", "test"),
        ("pkg/tests/helpers/test_builders.py", "test"),
        ("conftest.py", "support"),
        # Storybook story modules are support wherever they sit (#4613)
        ("src/Button.stories.tsx", "support"),
        ("src/design/Checkout.story.js", "support"),
        ("packages/ui/cypress/support/commands.ts", "support"),
        ("cypress/fixtures/user.json", "support"),
        # pytest config says nothing about other languages
        ("src/app/format.test.ts", "test"),
        ("pkg/server/handler_test.go", "test"),
    ],
)
def test_pytest_config_overrules_a_test_shaped_python_name(path: str, expected: str) -> None:
    got = "test" if is_test_path(path, roots=_ROOTS) else ""
    got = "support" if is_test_support_path(path, roots=_ROOTS) else got
    assert got == expected
    # Without the config the name decides, as it does for a bare pytest.
    assert is_test_related_path(path)


_PHPUNIT_ROOTS = read_phpunit_roots(
    [
        (
            "phpunit.xml.dist",
            """
            <phpunit>
                <testsuites>
                    <testsuite name="Suite">
                        <directory suffix="Test.php">./tests</directory>
                    </testsuite>
                </testsuites>
            </phpunit>
            """,
        )
    ]
)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        # Suite tests keep their test classification
        ("tests/RouterTest.php", "test"),
        # Laravel framework production classes named like tests are demoted
        ("src/Testing/Attributes/UnitTest.php", ""),
        ("src/Illuminate/Console/Concerns/CreatesMatchingTest.php", ""),
        ("src/Illuminate/Support/Testing/Fakes/ChainedBatchTruthTest.php", ""),
        # Non-PHP files are untouched by PHPUnit config
        ("src/app/format.test.ts", "test"),
        ("pkg/server/handler_test.go", "test"),
    ],
)
def test_phpunit_config_overrules_a_test_shaped_php_name(path: str, expected: str) -> None:
    got = "test" if is_test_path(path, phpunit_roots=_PHPUNIT_ROOTS) else ""
    got = "support" if is_test_support_path(path, phpunit_roots=_PHPUNIT_ROOTS) else got
    assert got == expected
    # Without the config, test-shaped PHP filenames decide
    if path.endswith(".php"):
        assert is_test_related_path(path)


@pytest.mark.parametrize(
    ("test_path", "source", "siblings", "named"),
    [
        ("tests/test_loader.py", "src/loader.py", (), True),
        ("tests/test_attention_golden.py", "src/attention.py", (), True),
        ("tests/test_loaders.py", "src/loader.py", (), False),
        ("tests/test_foo_bar.py", "src/foo.py", (), True),
        # A sibling the qualified name names exactly is that file's test.
        ("tests/test_foo_bar.py", "src/foo.py", ("src/foo_bar.py",), False),
        ("tests/test_foo_bar.py", "src/foo_bar.py", ("src/foo.py",), True),
        ("src/attempt.spawn-workspace.test.ts", "src/attempt.ts", (), True),
        # Multi-dot stems keep PurePath semantics in both directions.
        ("src/foo.test.ts", "src/foo.config.ts", (), False),
        ("src/foo.config.test.ts", "src/foo.config.ts", (), True),
        ("src/foo.config.test.ts", "src/foo.ts", ("src/foo.config.ts",), False),
        ("pkg/foo_bar_test.go", "pkg/foo.go", (), True),
        ("pkg/foo_bar_test.go", "pkg/foo.go", ("pkg/foo_bar.go",), False),
        ("src/FooBarTest.java", "src/Foo.java", (), True),
        ("src/FooBarTests.cs", "src/Foo.cs", ("src/FooBar.cs",), False),
        ("src/Footest.java", "src/Foo.java", (), False),
    ],
)
def test_a_test_named_for_a_file_may_carry_a_qualifier(test_path, source, siblings, named):
    assert names_test_for(test_path, source, siblings) is named


_DOTNET_PROJECTS = read_dotnet_test_projects(
    [
        (
            "acceptance/Acme.Acceptance.csproj",
            '<Project Sdk="Microsoft.NET.Sdk">\n'
            "  <PropertyGroup><IsTestProject>true</IsTestProject></PropertyGroup>\n"
            '  <ItemGroup><PackageReference Include="Microsoft.NET.Test.Sdk" Version="17.11.0" /></ItemGroup>\n'
            "</Project>\n",
        ),
        (
            "src/App/App.csproj",
            '<Project Sdk="Microsoft.NET.Sdk">\n'
            "  <PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup>\n"
            "</Project>\n",
        ),
    ]
)

_JS_ROOTS = read_js_test_roots(
    [
        (
            "core/vitest.config.ts",
            'export default defineConfig({ test: { include: ["**/*.vitest.ts"] } });\n',
        )
    ]
)


@pytest.mark.parametrize(
    ("path", "expected_with", "expected_without"),
    [
        ("acceptance/Authentication/AuthSteps.cs", "test", ""),
        ("acceptance/Authentication/AuthenticationTests.cs", "test", "test"),
        ("acceptance/Helpers/AuthHelper.cs", "support", ""),
        ("acceptance/Authentication/AuthFixtures.cs", "support", "support"),
        ("src/App/Program.cs", "", ""),
        ("src/App/Program.py", "", ""),
    ],
)
def test_dotnet_test_project_classifies_csharp_files(
    path: str, expected_with: str, expected_without: str
) -> None:
    got_with = "test" if is_test_path(path, dotnet_projects=_DOTNET_PROJECTS) else ""
    got_with = (
        "support" if is_test_support_path(path, dotnet_projects=_DOTNET_PROJECTS) else got_with
    )
    assert got_with == expected_with

    got_without = "test" if is_test_path(path) else ""
    got_without = "support" if is_test_support_path(path) else got_without
    assert got_without == expected_without


def test_js_runner_config_promotes_custom_pattern_test_file() -> None:
    # A custom-pattern test file is a test with roots and production without
    assert is_test_path("core/stream/charStream.vitest.ts", js_roots=_JS_ROOTS)
    assert not is_test_path("core/stream/charStream.vitest.ts")

    # A standard .test.ts file stays a test even under a config whose include leaves it out
    assert is_test_path("src/a.test.ts", js_roots=_JS_ROOTS)
    assert is_test_path("src/a.test.ts")


@pytest.mark.parametrize(
    ("path", "language"),
    [
        ("tests/test_app.py", "python"),
        ("src/conftest.py", "python"),
        ("src/app/__tests__/view.test.tsx", "typescript"),
        ("src/Foo.Tests/BarTests.cs", "csharp"),
        ("lib/app.rb", None),
    ],
)
def test_the_memoized_answer_is_the_classification(path: str, language: str | None) -> None:
    from repowise.core import test_paths

    expected = test_paths._classify_with_context(path, language)
    test_paths._classify_without_context.cache_clear()
    assert test_paths._classify(path, language) == expected
    # A second ask is served from the cache and still agrees.
    assert test_paths._classify(path, language) == expected
    assert test_paths._classify_without_context.cache_info().hits >= 1


@pytest.mark.parametrize("source", ["src/components/Button.tsx", "src/components/Button.jsx"])
def test_a_jsx_family_component_pairs_with_every_jsx_test_spelling(source: str) -> None:
    # #7123: a component tested as Button.spec.tsx, Button.spec.jsx or
    # Button.test.jsx read as untested because those tails were not paired
    names = paired_test_names(source)
    assert {"Button.spec.tsx", "Button.spec.jsx", "Button.test.jsx"} <= names


def test_a_non_js_file_does_not_pair_with_jsx_test_names() -> None:
    names = paired_test_names("app/button.py")
    assert not names & {"button.spec.tsx", "button.spec.jsx", "button.test.jsx"}


@pytest.mark.parametrize("source", ["src/lib/util.mjs", "src/lib/util.cjs"])
def test_a_js_module_file_pairs_with_its_mjs_and_cjs_test_spellings(source: str) -> None:
    # util.test.mjs is a test (Vitest and node --test collect it), and the .mts
    # and .cts tails pair, but the .mjs and .cjs ones did not
    names = paired_test_names(source)
    assert {"util.test.mjs", "util.spec.mjs", "util.test.cjs", "util.spec.cjs"} <= names
    assert names_test_for(f"src/lib/util.test{source[-4:]}", source)


@pytest.mark.parametrize(
    ("test_path", "source"),
    [
        ("tests/Unit/RouterTest.php", "src/Router.php"),
        ("Tests/AppTests/RouterTests.swift", "Sources/App/Router.swift"),
        ("Tests/RouterTest.swift", "Sources/App/Router.swift"),
        ("AppTests/RouterTests.m", "App/Router.m"),
        ("AppTests/RouterTests.mm", "App/Router.mm"),
        ("Acme.Tests/RouterTests.vb", "Acme/Router.vb"),
        ("test/RouterSpec.hs", "src/Router.hs"),
        ("tests/Unit/RouterRetryTest.php", "src/Router.php"),
        ("src/router_tests.rs", "src/router.rs"),
    ],
)
def test_a_class_named_test_pairs_in_every_language_that_names_one(test_path, source):
    # The registry reads RouterTest.php, RouterTests.swift and RouterSpec.hs as
    # tests, but only JVM, C# and Apex class names were paired with their source.
    # A Rust module in its own file follows the same table.
    assert is_test_path(test_path)
    assert names_test_for(test_path, source)
