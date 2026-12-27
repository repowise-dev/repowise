"""Tests for the Ruby (Gemfile, *.gemspec) and PHP (composer.json) parsers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repowise.core.ingestion.external_systems import (
    composer,
    extract_external_systems,
    gem,
    is_manifest_path,
    manifest_ecosystem,
)
from repowise.core.ingestion.external_systems.classifier import classify
from repowise.core.ingestion.external_systems.io_kind import classify_io_kind


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _composer(root: Path, rel: str, data: object) -> Path:
    return _write(root, rel, json.dumps(data))


def test_a_rails_and_a_laravel_repo_declare_their_systems(tmp_path):
    # The issue's repro: both used to come back empty.
    _write(tmp_path, "Gemfile", 'gem "rails"\ngem "pg"\ngem "sentry-ruby"\ngem "stripe"\n')
    _composer(
        tmp_path,
        "composer.json",
        {
            "require": {
                "laravel/framework": "^11.0",
                "stripe/stripe-php": "^13.0",
                "sentry/sentry-laravel": "^4.1",
            }
        },
    )
    records = extract_external_systems(tmp_path)
    assert {(r.ecosystem, r.name) for r in records} == {
        ("gem", "rails"),
        ("gem", "pg"),
        ("gem", "sentry-ruby"),
        ("gem", "stripe"),
        ("composer", "laravel/framework"),
        ("composer", "stripe/stripe-php"),
        ("composer", "sentry/sentry-laravel"),
    }


_GEMFILE = """\
source "https://rubygems.org"
ruby "3.2.2"

gem "rails", "~> 7.1", ">= 7.1.2"
gem "pg"
gem "bootsnap", require: false
gem "rspec-rails", group: [:development, :test]
gem "web-console", groups: %i[development]
gem "lograge", :group => :production

group :development, :test do
  gem "debug", platforms: %i[mri windows]
  if RUBY_VERSION >= "3.3"
    gem "irb"
  end
  gem "rubocop", require: false
end

group :test do
  gem "capybara"
end

group(:production, :development) do
  gem "puma"
end

platforms :jruby do
  gem "activerecord-jdbc-adapter"
end
"""


def test_gemfile_groups_decide_which_gems_are_dev(tmp_path):
    records = gem.parse(_write(tmp_path, "Gemfile", _GEMFILE), tmp_path)
    assert {r.name: (r.version, r.is_dev_dep) for r in records} == {
        "rails": ("~> 7.1, >= 7.1.2", False),
        "pg": (None, False),
        "bootsnap": (None, False),
        "rspec-rails": (None, True),
        "web-console": (None, True),
        "lograge": (None, False),
        "debug": (None, True),
        # Inside an ``if`` inside the group: still dev.
        "irb": (None, True),
        # After the ``if``'s ``end``: the group is still open.
        "rubocop": (None, True),
        "capybara": (None, True),
        # A gem in a non-dev group as well is needed to run.
        "puma": (None, False),
        "activerecord-jdbc-adapter": (None, False),
    }
    assert {r.ecosystem for r in records} == {"gem"}
    assert {r.declared_in for r in records} == {"Gemfile"}


def test_gemfile_skips_local_gems_and_names_it_cannot_read(tmp_path):
    text = """\
gemspec
gem "billing", path: "engines/billing"
gem "core", :path => "../core"
gem "payments",
    path: "engines/payments"
path "components" do
  gem "auth"
end
gem "rack", github: "rack/rack"
gem "kaminari", git: "https://github.com/kaminari/kaminari.git#main"
gem ENV.fetch("DB_GEM", "pg")
gem "adapter-#{ENV["DB"]}"
group *custom_groups do
  gem "pry"
end
gem "faraday" # gem "not-a-gem"
# gem "commented-out"
"""
    records = gem.parse(_write(tmp_path, "Gemfile", text), tmp_path)
    # git gems are still external; path gems are the repo's own code.
    assert [r.name for r in records] == ["rack", "kaminari", "faraday"]


@pytest.mark.parametrize(
    "text",
    [
        'group :test do\n  gem "rspec"\n',  # a group never closed
        'gem "rack"\nend\ngem "rspec"\n',  # an end with nothing open
    ],
)
def test_a_gemfile_whose_blocks_do_not_balance_declares_nothing(tmp_path, text):
    assert gem.parse(_write(tmp_path, "Gemfile", text), tmp_path) == []


def test_gemspec_runtime_and_development_dependencies(tmp_path):
    text = """\
Gem::Specification.new do |spec|
  spec.name = "acme-client"
  spec.version = Acme::VERSION
  spec.add_dependency "faraday", "~> 2.0"
  spec.add_runtime_dependency("sentry-ruby", ">= 5", "< 6")
  spec.add_dependency "acme-core", Acme::VERSION
  spec.add_development_dependency "rspec", "~> 3.12"
  # spec.add_dependency "commented-out"
end
"""
    records = gem.parse(_write(tmp_path, "acme-client.gemspec", text), tmp_path)
    assert {r.name: (r.version, r.is_dev_dep) for r in records} == {
        "faraday": ("~> 2.0", False),
        "sentry-ruby": (">= 5, < 6", False),
        "acme-core": (None, False),
        "rspec": ("~> 3.12", True),
    }
    assert {r.declared_in for r in records} == {"acme-client.gemspec"}


def test_a_gemspec_rubygems_generated(tmp_path):
    text = (
        "Gem::Specification.new do |s|\n"
        '  s.name = "acme".freeze\n'
        '  s.add_runtime_dependency(%q<rack>.freeze, ["~> 2.2".freeze])\n'
        '  s.add_runtime_dependency(%q<json>.freeze, [">= 1.0".freeze, "< 3".freeze])\n'
        '  s.add_development_dependency(%q<rspec>.freeze, ["~> 3.0".freeze])\n'
        "end\n"
    )
    records = gem.parse(_write(tmp_path, "acme.gemspec", text), tmp_path)
    assert [(r.name, r.version, r.is_dev_dep) for r in records] == [
        ("rack", "~> 2.2", False),
        ("json", ">= 1.0, < 3", False),
        ("rspec", "~> 3.0", True),
    ]


def test_a_gemspec_list_with_a_constant_has_no_version(tmp_path):
    text = (
        "Gem::Specification.new do |s|\n"
        '  s.add_dependency "json", [">= 1.0", JSON_UPPER]\n'
        '  s.add_dependency "rack", [">= 2.0", "< 4"]\n'
        "end\n"
    )
    records = gem.parse(_write(tmp_path, "acme.gemspec", text), tmp_path)
    assert [(r.name, r.version) for r in records] == [("json", None), ("rack", ">= 2.0, < 4")]


def test_a_gem_declared_for_dev_and_to_run_is_runtime(tmp_path):
    text = (
        "Gem::Specification.new do |s|\n"
        '  s.add_development_dependency "rake", "~> 13.0"\n'
        '  s.add_dependency "rake", ">= 12"\n'
        "end\n"
    )
    records = gem.parse(_write(tmp_path, "tool.gemspec", text), tmp_path)
    assert [(r.name, r.version, r.is_dev_dep) for r in records] == [("rake", ">= 12", False)]


@pytest.mark.parametrize(
    ("path", "ecosystem"),
    [
        ("Gemfile", "gem"),
        ("engines/billing/billing.gemspec", "gem"),
        ("composer.json", "composer"),
        ("Gemfile.lock", None),
        ("composer.lock", None),
    ],
)
def test_ruby_and_php_manifests_are_recognised(path, ecosystem):
    assert manifest_ecosystem(path) == ecosystem
    assert is_manifest_path(path) is (ecosystem is not None)


def test_a_gem_the_repo_holds_is_not_external(tmp_path):
    _write(tmp_path, "Gemfile", 'gemspec\ngem "acme-core", path: "core"\n')
    _write(
        tmp_path,
        "acme.gemspec",
        'Gem::Specification.new do |s|\n  s.name = "acme"\n'
        '  s.add_dependency "acme-core"\n  s.add_dependency "faraday"\nend\n',
    )
    _write(
        tmp_path,
        "core/acme-core.gemspec",
        "Gem::Specification.new do |s|\n  s.name = %q{acme-core}\n"
        '  s.add_dependency "redis"\nend\n',
    )
    records = extract_external_systems(tmp_path)
    assert {(r.name, r.declared_in) for r in records} == {
        ("faraday", "acme.gemspec"),
        ("redis", "core/acme-core.gemspec"),
    }


def test_composer_require_and_require_dev(tmp_path):
    manifest = _composer(
        tmp_path,
        "composer.json",
        {
            "name": "acme/shop",
            "require": {
                "php": "^8.2",
                "ext-json": "*",
                "lib-curl": "*",
                "composer-plugin-api": "^2.0",
                "laravel/framework": "^11.0",
                "stripe/stripe-php": "^13.0",
                "guzzlehttp/guzzle": "^7.8",
            },
            "require-dev": {
                "phpunit/phpunit": "^10.5",
                # Declared to run as well: the runtime entry wins.
                "laravel/framework": "^11.0",
            },
        },
    )
    records = composer.parse(manifest, tmp_path)
    # Platform requirements (php, extensions, libraries, Composer's APIs) are no package.
    assert {r.name: (r.version, r.is_dev_dep, r.category) for r in records} == {
        "laravel/framework": ("^11.0", False, "framework"),
        "stripe/stripe-php": ("^13.0", False, "service"),
        "guzzlehttp/guzzle": ("^7.8", False, "library"),
        "phpunit/phpunit": ("^10.5", True, "tool"),
    }
    guzzle = next(r for r in records if r.name == "guzzlehttp/guzzle")
    assert guzzle.io_kind == "network"
    assert {r.ecosystem for r in records} == {"composer"}


def test_composer_skips_vendored_and_first_party_packages(tmp_path):
    _composer(
        tmp_path,
        "composer.json",
        {
            "repositories": [{"type": "path", "url": "packages/*"}],
            "require": {"acme/billing": "@dev", "monolog/monolog": "^3.0"},
        },
    )
    _composer(
        tmp_path,
        "packages/billing/composer.json",
        {"name": "acme/billing", "require": {"brick/money": "^0.9"}},
    )
    # Committed installs: what composer put there, not what the repo declares.
    _composer(
        tmp_path,
        "vendor/guzzlehttp/guzzle/composer.json",
        {"name": "guzzlehttp/guzzle", "require": {"psr/http-message": "^2.0"}},
    )
    records = extract_external_systems(tmp_path)
    assert {(r.name, r.declared_in) for r in records} == {
        ("monolog/monolog", "composer.json"),
        ("brick/money", "packages/billing/composer.json"),
    }


@pytest.mark.parametrize("text", ["{not json", "[]", '{"require": ["laravel/framework"]}'])
def test_an_unreadable_composer_json_declares_nothing(tmp_path, text):
    assert composer.parse(_write(tmp_path, "composer.json", text), tmp_path) == []


def test_classifier_knows_common_gems_and_packages():
    assert {
        name: classify(name)
        for name in (
            "rails",
            "sentry-ruby",
            "sentry-rails",
            "rspec",
            "rubocop",
            "laravel/framework",
            "symfony/framework-bundle",
            "sentry/sentry-laravel",
            "aws/aws-sdk-php",
            "phpstan/phpstan",
        )
    } == {
        "rails": "framework",
        "sentry-ruby": "service",
        "sentry-rails": "service",
        "rspec": "tool",
        "rubocop": "tool",
        "laravel/framework": "framework",
        "symfony/framework-bundle": "framework",
        "sentry/sentry-laravel": "service",
        "aws/aws-sdk-php": "service",
        "phpstan/phpstan": "tool",
    }
    assert classify_io_kind("doctrine/dbal") == "db"
    assert classify_io_kind("predis/predis") == "db"


def test_names_other_ecosystems_share_keep_their_category():
    # The tables are keyed by name alone: a gem spelled like an npm or PyPI
    # package must not move that package (npm ``pg``, ``aws-sdk-client-mock``).
    assert classify("pg") == "library"
    assert classify("aws-sdk-client-mock") == "library"
    assert classify_io_kind("pg") == "db"
