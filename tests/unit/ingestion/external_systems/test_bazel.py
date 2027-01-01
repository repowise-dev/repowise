"""Tests for the Bazel BUILD reader."""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion.external_systems import bazel


def _write(tmp_path: Path, rel: str, text: str) -> Path:
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_cc_library_with_srcs_and_hdrs(tmp_path):
    _write(tmp_path, "lib/BUILD.bazel", """
cc_library(
    name = "strings",
    srcs = ["str.cc", "str_util.cc"],
    hdrs = ["str.h"],
    deps = ["//base:logging"],
    includes = ["."],
)
""")
    bf = bazel.parse_bazel_build(tmp_path / "lib/BUILD.bazel", repo_root=tmp_path)
    assert bf.package == "lib"
    assert len(bf.targets) == 1
    t = bf.targets[0]
    assert t.name == "strings"
    assert t.kind == "cc_library"
    assert "lib/str.cc" in t.srcs
    assert "lib/str.h" in t.hdrs
    assert "//base:logging" in t.deps


def test_cc_test_is_testonly(tmp_path):
    _write(tmp_path, "BUILD", """
cc_test(
    name = "str_test",
    srcs = ["str_test.cc"],
    deps = [":strings", "@gtest//:gtest_main"],
)
""")
    bf = bazel.parse_bazel_build(tmp_path / "BUILD", repo_root=tmp_path)
    assert bf.targets[0].testonly is True
    assert bf.targets[0].kind == "cc_test"


def test_label_resolution(tmp_path):
    _write(tmp_path, "src/foo/BUILD.bazel", """
cc_binary(
    name = "tool",
    srcs = ["main.cc", "//src/foo:helper.cc", ":local.cc"],
)
""")
    bf = bazel.parse_bazel_build(tmp_path / "src/foo/BUILD.bazel", repo_root=tmp_path)
    srcs = bf.targets[0].srcs
    assert "src/foo/main.cc" in srcs
    assert "src/foo/helper.cc" in srcs
    assert "src/foo/local.cc" in srcs


def test_comment_with_apostrophe_keeps_targets_apart(tmp_path):
    _write(tmp_path, "BUILD", """
cc_library(
    name = "foo",
    # Don't list generated headers here.
    srcs = ["foo.cc"],
    hdrs = ["foo.h"],
)

cc_library(
    name = "bar",
    srcs = ["bar.cc"],
    deps = [":foo"],
)
""")
    bf = bazel.parse_bazel_build(tmp_path / "BUILD", repo_root=tmp_path)
    by_name = {t.name: t for t in bf.targets}
    assert sorted(by_name) == ["bar", "foo"]
    assert by_name["foo"].srcs == ["foo.cc"]
    assert by_name["foo"].hdrs == ["foo.h"]
    assert by_name["bar"].hdrs == []


def test_trailing_comment_in_list_keeps_next_attribute(tmp_path):
    _write(tmp_path, "BUILD", """
cc_library(
    name = "foo",
    srcs = [
        "foo.cc",  # Don't reorder.
        "util.cc",
    ],
    deps = [":bar"],  # "quoted (text
)
""")
    t = bazel.parse_bazel_build(tmp_path / "BUILD", repo_root=tmp_path).targets[0]
    assert t.srcs == ["foo.cc", "util.cc"]
    assert t.deps == [":bar"]


def test_hash_inside_string_is_not_a_comment(tmp_path):
    _write(tmp_path, "BUILD", """
cc_library(
    name = "c#interop",
    srcs = ["interop.cc"],
)
""")
    t = bazel.parse_bazel_build(tmp_path / "BUILD", repo_root=tmp_path).targets[0]
    assert t.name == "c#interop"
    assert t.srcs == ["interop.cc"]


def test_hash_after_line_continuation_in_string_is_not_a_comment(tmp_path):
    _write(tmp_path, "BUILD", r"""
cc_test(
    name = "filter_test",
    args = ["--input=a \
        #b"],
    srcs = ["filter_test.cc"],
    deps = [":filter"],
)
""")
    t = bazel.parse_bazel_build(tmp_path / "BUILD", repo_root=tmp_path).targets[0]
    assert t.srcs == ["filter_test.cc"]
    assert t.deps == [":filter"]


def test_single_quoted_strings(tmp_path):
    _write(tmp_path, "BUILD", """
cc_library(
    name = 'strings',
    srcs = ['str.cc', "it's.cc"],
    deps = [':base'],
)
""")
    t = bazel.parse_bazel_build(tmp_path / "BUILD", repo_root=tmp_path).targets[0]
    assert t.name == "strings"
    assert t.srcs == ["str.cc", "it's.cc"]
    assert t.deps == [":base"]


def test_is_bazel_repo(tmp_path):
    assert bazel.is_bazel_repo(tmp_path) is False
    (tmp_path / "MODULE.bazel").write_text("module(name='x')", encoding="utf-8")
    assert bazel.is_bazel_repo(tmp_path) is True


def test_malformed_does_not_raise(tmp_path):
    p = _write(tmp_path, "BUILD", "cc_library(name = ")
    bf = bazel.parse_bazel_build(p, repo_root=tmp_path)
    assert bf.targets == []
