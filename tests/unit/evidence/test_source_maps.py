"""Bundled profile positions must join the original source, across readers."""

import json
from dataclasses import replace

import pytest

from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.profile_convert import convert_profile
from repowise.core.evidence.profile_formats import profile_formats
from repowise.core.frame_resolver import checkout_reader

from .test_cpuprofile import _ingest_checkout, _profile, _sym


@pytest.fixture
def bundle(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.ts").write_text("function original() {}\n", encoding="utf-8")
    (tmp_path / "bundle.js").write_text(
        "function a() {}\n//# sourceMappingURL=bundle.js.map\n", encoding="utf-8"
    )
    data = {"version": 3, "sources": ["src/app.ts"], "names": ["original"],
            "mappings": "AAASA"}
    (tmp_path / "bundle.js.map").write_text(json.dumps(data), encoding="utf-8")
    return tmp_path, data


def _run(root, fmt):
    path = (root / "bundle.js").as_uri()
    if fmt == "cpuprofile":
        data = _profile([(1, "(root)", "", -1, -1, [2]),
                         (2, "a", path, 0, 9, [])], [2])
    elif fmt == "speedscope":
        data = json.dumps({"$schema": "https://www.speedscope.app/file-format-schema.json",
                           "shared": {"frames": [{"name": "a", "file": path,
                                                   "line": 1, "col": 10}]},
                           "profiles": [{"type": "sampled", "name": "test", "unit": "none",
                                         "startValue": 0, "endValue": 1,
                                         "samples": [[0]], "weights": [1]}]}).encode()
    else:
        data = f"a ({path}:1) 1\n".encode()
    return profile_formats.get(fmt).read(data)


@pytest.mark.parametrize("fmt", ["cpuprofile", "speedscope", "collapsed"])
def test_profiles_join_the_original_typescript_file(bundle, fmt):
    root, _ = bundle
    result = convert_profile(
        _run(root, fmt), root=str(root), value_kind="cpu",
        symbols_by_file={"src/app.ts": [_sym("src/app.ts", "original", 1, 1, "function")]},
        read_lines=checkout_reader(root),
    )
    assert [s["path"] for s in result.document["symbols"]] == ["src/app.ts"]
    assert result.repo_self == result.total > 0
    assert result.document["symbols"][0]["function"] == "original"


@pytest.mark.parametrize("change", ["missing", "remote", "escape", "invalid"])
def test_bad_maps_are_explicit_refusals(bundle, change):
    root, data = bundle
    if change == "missing":
        (root / "bundle.js.map").unlink()
    elif change == "remote":
        (root / "bundle.js").write_text("//# sourceMappingURL=https://example.com/a.map\n")
    else:
        if change == "escape":
            data["sources"] = ["../outside.ts"]
        else:
            data["mappings"] = "!"
        (root / "bundle.js.map").write_text(json.dumps(data))
    # The refusal names the bundle whose map could not be used.
    with pytest.raises(EvidenceFormatError, match=r"source map.*\(in bundle\.js\)"):
        convert_profile(_run(root, "cpuprofile"), root=str(root), value_kind="cpu",
                        symbols_by_file={}, read_lines=checkout_reader(root))


@pytest.mark.parametrize(
    ("mappings", "body", "func"),
    [
        # tsc leaves a shebang line unmapped: the module body at 1:1 has no position.
        (";AAASA", (0, 0), (1, 9)),
        # A generated segment with no source (a helper the compiler wrote).
        ("S;AAASA", (0, 10), (1, 9)),
        # A frame that starts before its line's first mapped segment.
        ("AAASA;SAASA", (1, 0), (0, 9)),
    ],
)
def test_an_unmapped_frame_is_skipped_and_the_rest_joins(tmp_path, mappings, body, func):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.ts").write_text("function original() {}\n", encoding="utf-8")
    (tmp_path / "bundle.js").write_text(
        "#!/usr/bin/env node\nfunction a() {}\n//# sourceMappingURL=bundle.js.map\n",
        encoding="utf-8",
    )
    data = {"version": 3, "sources": ["src/app.ts"], "names": ["original"], "mappings": mappings}
    (tmp_path / "bundle.js.map").write_text(json.dumps(data), encoding="utf-8")
    url = (tmp_path / "bundle.js").as_uri()
    run = profile_formats.get("cpuprofile").read(_profile(
        [(1, "(root)", "", -1, -1, [2]), (2, "", url, *body, [3]), (3, "a", url, *func, [])],
        [2, 3, 3],
    ))
    result = convert_profile(
        run, root=str(tmp_path), value_kind="cpu",
        symbols_by_file={"src/app.ts": [_sym("src/app.ts", "original", 1, 1, "function")]},
        read_lines=checkout_reader(tmp_path),
    )
    # The unmapped frame is counted, never joined; the mapped one still joins.
    assert [(s["path"], s["function"]) for s in result.document["symbols"]] == [
        ("src/app.ts", "original")
    ]
    assert result.document["skipped"] == {"not_indexed": 1}


def test_a_columnless_frame_on_a_line_with_no_source_is_skipped(bundle):
    root, data = bundle
    data["mappings"] = "S"
    (root / "bundle.js.map").write_text(json.dumps(data))
    result = convert_profile(_run(root, "collapsed"), root=str(root), value_kind="cpu",
                             symbols_by_file={}, read_lines=checkout_reader(root))
    assert result.document["skipped"] == {"not_indexed": 1}


def test_a_frame_past_the_maps_last_line_refuses_the_profile(bundle):
    # The map holds one line and the frame starts on the third: another build's map.
    root, _ = bundle
    url = (root / "bundle.js").as_uri()
    run = profile_formats.get("cpuprofile").read(
        _profile([(1, "(root)", "", -1, -1, [2]), (2, "a", url, 2, 9, [])], [2])
    )
    with pytest.raises(EvidenceFormatError, match=r"outside the map.*\(in bundle\.js\)"):
        convert_profile(run, root=str(root), value_kind="cpu",
                        symbols_by_file={}, read_lines=checkout_reader(root))


@pytest.mark.parametrize("source", ["webpack://_N_E/./src/app.ts", "webpack:///src/app.ts"])
def test_webpack_sources_join_the_original_file(bundle, source):
    root, data = bundle
    data["sources"] = [source]
    (root / "bundle.js.map").write_text(json.dumps(data))
    result = convert_profile(
        _run(root, "cpuprofile"), root=str(root), value_kind="cpu",
        symbols_by_file={"src/app.ts": [_sym("src/app.ts", "original", 1, 1, "function")]},
        read_lines=checkout_reader(root),
    )
    assert [s["path"] for s in result.document["symbols"]] == ["src/app.ts"]


def test_a_nested_next_bundle_joins_the_apps_source(tmp_path):
    (tmp_path / "apps/web/src").mkdir(parents=True)
    (tmp_path / "apps/web/src/app.ts").write_text("function original() {}\n", encoding="utf-8")
    chunks = tmp_path / "apps/web/.next/static/chunks"
    chunks.mkdir(parents=True)
    (chunks / "bundle.js").write_text(
        "function a() {}\n//# sourceMappingURL=bundle.js.map\n", encoding="utf-8"
    )
    (chunks / "bundle.js.map").write_text(json.dumps(
        {"version": 3, "names": ["original"], "mappings": "AAASA",
         "sources": ["webpack://_N_E/./src/app.ts", "webpack://_N_E/?3f2a"]}))
    data = _profile([(1, "(root)", "", -1, -1, [2]),
                     (2, "a", (chunks / "bundle.js").as_uri(), 0, 9, [])], [2])
    rel = "apps/web/src/app.ts"
    result = convert_profile(
        profile_formats.get("cpuprofile").read(data), root=str(tmp_path), value_kind="cpu",
        symbols_by_file={rel: [_sym(rel, "original", 1, 1, "function")]},
        read_lines=checkout_reader(tmp_path),
    )
    assert [s["path"] for s in result.document["symbols"]] == [rel]


@pytest.mark.parametrize(("source", "found"), [
    # Next.js: relative to the app's build context, not to the chunk's map.
    ("webpack://_N_E/./src/x.ts", "apps/web/src/x.ts"),
    # A monorepo package outside the app's context.
    ("webpack://_N_E/../../packages/ui/b.ts", "packages/ui/b.ts"),
    # A module that is not a checkout file reads from the map's directory.
    ("webpack://_N_E/webpack/runtime/load", "apps/web/.next/static/webpack/runtime/load"),
    # A module that names no file never becomes one.
    ("webpack://_N_E/?3f2a", "apps/web/.next/static/<webpack module>"),
    ("webpack://ns/C:/x.ts", "apps/web/.next/static/<webpack module>"),
    ("webpack://_N_E/a%00b.ts", "apps/web/.next/static/<webpack module>"),
    # A loader's query or fragment does not change the file.
    ("webpack://_N_E/./src/x.ts?vue&type=script#frag", "apps/web/src/x.ts"),
])
def test_webpack_sources_resolve_against_the_build_context(source, found):
    from repowise.core.evidence.source_maps import _decode

    files = {"apps/web/src/x.ts", "packages/ui/b.ts"}
    lines = _decode(json.dumps({"version": 3, "sources": [source], "mappings": "AAAA"}),
                    "apps/web/.next/static/a.js.map", files.__contains__)
    assert lines[0][0].source == found


@pytest.mark.parametrize("source", ["webpack:///../outside.ts", "https://example.com/src/x.ts",
                                    "webpack-internal:///./src/x.ts", "webpack://[_N_E/./src/x.ts"])
def test_webpack_paths_stay_inside_the_checkout(source):
    from repowise.core.evidence.source_maps import _decode

    with pytest.raises(EvidenceFormatError, match="source map"):
        _decode(json.dumps({"version": 3, "sources": [source], "mappings": "AAAA"}),
                "a.js.map", lambda _: True)


def test_ingestion_loads_the_original_symbols_before_joining(bundle):
    root, _ = bundle
    files = {name: (root / name).read_text(encoding="utf-8")
             for name in ["src/app.ts", "bundle.js", "bundle.js.map"]}
    data = _profile([(1, "(root)", "", -1, -1, [2]),
                     (2, "a", (root / "bundle.js").as_uri(), 0, 9, [])], [2])
    payload = _ingest_checkout(
        root, files, data, {"src/app.ts": [_sym("src/app.ts", "original", 1, 1, "function")]},
        {"bundle.js": "generated"},
    )
    assert payload["stored"] is True
    assert payload["matched"] == 1
    assert payload["conversion"]["repo_self_share"] == 1
    assert payload["conversion"]["library_share"] == 0


@pytest.mark.parametrize("mappings", ["AAASA,CAAA", "SAASA", "A,SAASA"])
def test_columnless_frames_cannot_guess_a_mapping(bundle, mappings):
    root, data = bundle
    data["mappings"] = mappings
    (root / "bundle.js.map").write_text(json.dumps(data))
    with pytest.raises(EvidenceFormatError, match=r"source map.*column"):
        convert_profile(_run(root, "collapsed"), root=str(root), value_kind="cpu",
                        symbols_by_file={}, read_lines=checkout_reader(root))


def test_source_root_and_delta_state_across_lines():
    from repowise.core.evidence.source_maps import _decode

    lines = _decode(json.dumps({"version": 3, "sources": ["a.ts", "b.ts"],
                                "sourceRoot": "../src", "names": ["first", "second"],
                                "mappings": "AAESA;ACGRC;;ADHSD"}), "dist/bundle.js.map")
    assert (lines[0][0].source, lines[0][0].line, lines[0][0].original_column,
            lines[0][0].name) == ("src/a.ts", 3, 10, "first")
    assert (lines[1][0].source, lines[1][0].line, lines[1][0].original_column,
            lines[1][0].name) == ("src/b.ts", 6, 2, "second")
    assert lines[2] == []
    assert (lines[3][0].source, lines[3][0].line, lines[3][0].original_column,
            lines[3][0].name) == ("src/a.ts", 3, 11, "first")


@pytest.mark.parametrize("mappings", ["g", "!", "AA", "AAA", "AAAAAA", "DAAA",
                                      "ACAA", "AADA", "AAAD", "AAAAC", "gggggggggA"])
def test_invalid_vlq_or_indices_are_refused(mappings):
    from repowise.core.evidence.source_maps import _decode

    with pytest.raises(EvidenceFormatError, match="source map"):
        _decode(json.dumps({"version": 3, "sources": ["a.ts"], "mappings": mappings}), "a.map")


@pytest.mark.parametrize("dirty", ["bundle.js", "bundle.js.map"])
def test_dirty_bundle_or_map_is_not_used(bundle, dirty):
    root, _ = bundle
    with pytest.raises(EvidenceFormatError, match="differs from the indexed commit"):
        convert_profile(_run(root, "cpuprofile"), root=str(root), value_kind="cpu",
                        symbols_by_file={}, read_lines=checkout_reader(root), dirty_paths=[dirty])


@pytest.mark.parametrize("problem", ["inline", "remote", "webpack-internal", "indexed", "invalid"])
def test_unusable_generated_maps_remain_library_frames(bundle, problem):
    root, data = bundle
    if problem in ("inline", "remote"):
        url = "data:application/json;base64,e30=" if problem == "inline" else "https://example.com/a.map"
        (root / "bundle.js").write_text(f"//# sourceMappingURL={url}\n")
    else:
        if problem == "webpack-internal":
            data["sources"] = ["webpack-internal:///./src/app.ts"]
        elif problem == "indexed":
            data["sections"] = []
        else:
            data["mappings"] = "!"
        (root / "bundle.js.map").write_text(json.dumps(data))
    run = _run(root, "cpuprofile")
    result = convert_profile(run, root=str(root), value_kind="cpu", symbols_by_file={},
                             origins={"bundle.js": "generated"}, read_lines=checkout_reader(root))
    assert result.libraries == result.total > 0
    assert result.document["symbols"] == []
    # The same unsupported map on maintained code remains an explicit refusal.
    with pytest.raises(EvidenceFormatError, match="source map"):
        convert_profile(run, root=str(root), value_kind="cpu", symbols_by_file={},
                        read_lines=checkout_reader(root))


@pytest.mark.parametrize("dirty", ["bundle.js", "BUNDLE.JS.MAP", r"sub\..\bundle.js"])
def test_windows_dirty_paths_use_the_resolvers_case_and_separator_rules(dirty):
    from repowise.core.evidence.profile_formats.model import ProfileRun, Stack
    from repowise.core.frame_resolver import ProfileFrame

    files = {"bundle.js": ["//# sourceMappingURL=bundle.js.map"],
             "bundle.js.map": [json.dumps({"version": 3, "sources": ["src/app.ts"],
                                           "mappings": "AAAA"})]}
    run = ProfileRun((ProfileFrame("C:/SRC/Bundle.js", 1, "javascript", "a", 1),),
                     (Stack((0,), 1, 1),), "samples", "cpu")
    with pytest.raises(EvidenceFormatError, match="differs from the indexed commit"):
        convert_profile(run, root="C:/src", symbols_by_file={}, dirty_paths=[dirty],
                        read_lines=lambda p: files.get(p.casefold()))


def _vlq(value: int) -> str:
    digits = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    value = (-value << 1) | 1 if value < 0 else value << 1
    out = ""
    while True:
        digit, value = value & 31, value >> 5
        out += digits[digit | (32 if value else 0)]
        if not value:
            return out


def _mappings(lines: list[list[tuple[int, ...]]]) -> str:
    """Absolute segments ``(column, source, line, column[, name])``, 0-based, as VLQ."""
    state = [0, 0, 0, 0]
    encoded = []
    for segments in lines:
        column, parts = 0, []
        for seg in segments:
            fields = [seg[0] - column]
            column = seg[0]
            for i, value in enumerate(seg[1:]):
                fields.append(value - state[i])
                state[i] = value
            parts.append("".join(_vlq(v) for v in fields))
        encoded.append(",".join(parts))
    return ";".join(encoded)


def _write_bundle(root, rel, map_doc):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    name = path.name
    path.write_text(f"function a() {{}} function b() {{}}\n//# sourceMappingURL={name}.map\n",
                    encoding="utf-8")
    if map_doc is not None:
        (path.parent / f"{name}.map").write_text(
            map_doc if isinstance(map_doc, str) else json.dumps(map_doc), encoding="utf-8")


def _chain(root, depth):
    """A facade bundle over *depth* - 1 inner bundles, the last mapped to ``src/app.ts``.

    The innermost bundle has two functions on one line (``first`` at column 0,
    ``second`` at 16); every outer link points at column 16, so only a lookup
    that carries the column through every map lands on ``second``.
    """
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src/app.ts").write_text("function first() {}\n\n\n\nfunction second() {}\n",
                                     encoding="utf-8")
    bundles = [f"packages/p{i}/dist/index.mjs" for i in range(depth)]
    for i, rel in enumerate(bundles):
        if i == depth - 1:
            doc = {"version": 3, "sources": ["../../../src/app.ts"], "names": ["first", "second"],
                   "mappings": _mappings([[(0, 0, 0, 0, 0), (16, 0, 4, 0, 1)]])}
        else:
            doc = {"version": 3, "sources": [f"../../p{i + 1}/dist/index.mjs"], "names": [],
                   "mappings": _mappings([[(0, 0, 0, 16)]])}
        _write_bundle(root, rel, doc)
    return bundles


def _facade_run(root, rel="packages/p0/dist/index.mjs"):
    url = (root / rel).as_uri()
    return profile_formats.get("cpuprofile").read(
        _profile([(1, "(root)", "", -1, -1, [2]), (2, "a", url, 0, 9, [])], [2]))


_APP = {"src/app.ts": [_sym("src/app.ts", "first", 1, 1, "function"),
                       _sym("src/app.ts", "second", 5, 5, "function")]}


@pytest.mark.parametrize("depth", [2, 3])
def test_chained_maps_join_the_innermost_source(tmp_path, depth):
    # A facade package re-bundles another package's dist, which has its own map.
    _chain(tmp_path, depth)
    result = convert_profile(_facade_run(tmp_path), root=str(tmp_path), value_kind="cpu",
                             symbols_by_file=_APP, read_lines=checkout_reader(tmp_path))
    assert [(s["path"], s["function"]) for s in result.document["symbols"]] == [
        ("src/app.ts", "second")
    ]
    assert result.repo_self == result.total > 0


def _break(root, how):
    inner = root / "packages/p1/dist/index.mjs.map"
    if how == "missing":
        inner.unlink()
    elif how == "invalid":
        inner.write_text("{not json", encoding="utf-8")
    elif how == "remote":
        (root / "packages/p1/dist/index.mjs").write_text(
            "function a() {}\n//# sourceMappingURL=https://example.com/a.map\n", encoding="utf-8")
    elif how == "past_end":
        # The outer map points at line 3; the inner map holds one line: another build's map.
        outer = root / "packages/p0/dist/index.mjs.map"
        doc = json.loads(outer.read_text(encoding="utf-8"))
        doc["mappings"] = _mappings([[(0, 0, 2, 16)]])
        outer.write_text(json.dumps(doc), encoding="utf-8")
    elif how == "past_text":
        # The outer map points past the end of the inner bundle's line: a stale pair.
        outer = root / "packages/p0/dist/index.mjs.map"
        doc = json.loads(outer.read_text(encoding="utf-8"))
        doc["mappings"] = _mappings([[(0, 0, 0, 500)]])
        outer.write_text(json.dumps(doc), encoding="utf-8")
    elif how == "unmapped":
        doc = json.loads(inner.read_text(encoding="utf-8"))
        # The inner line's only segment starts after the column the outer map points at.
        doc["mappings"] = _mappings([[(20, 0, 0, 0, 0)]])
        inner.write_text(json.dumps(doc), encoding="utf-8")
    elif how == "cycle":
        doc = json.loads(inner.read_text(encoding="utf-8"))
        doc.update(sources=["../../p0/dist/index.mjs"], names=[],
                   mappings=_mappings([[(0, 0, 0, 16)]]))
        inner.write_text(json.dumps(doc), encoding="utf-8")


@pytest.mark.parametrize("how", ["missing", "invalid", "remote", "past_end", "past_text", "unmapped", "cycle"])
def test_a_broken_inner_map_leaves_the_frame_unjoined(tmp_path, how):
    # Silence over a guess: no row, no refusal of the run, and never the inner bundle's position.
    _chain(tmp_path, 3)
    _break(tmp_path, how)
    result = convert_profile(_facade_run(tmp_path), root=str(tmp_path), value_kind="cpu",
                             symbols_by_file=_APP, read_lines=checkout_reader(tmp_path))
    assert result.document["symbols"] == []
    assert result.document["skipped"] == {"not_indexed": 1}


def test_a_chain_longer_than_the_cap_is_unjoined(tmp_path):
    from repowise.core.evidence.source_maps import MAX_CHAINED_MAPS

    _chain(tmp_path, MAX_CHAINED_MAPS + 2)
    result = convert_profile(_facade_run(tmp_path), root=str(tmp_path), value_kind="cpu",
                             symbols_by_file=_APP, read_lines=checkout_reader(tmp_path))
    assert result.document["skipped"] == {"not_indexed": 1}
    # One map fewer still joins.
    _chain(tmp_path / "ok", MAX_CHAINED_MAPS + 1)
    ok = convert_profile(_facade_run(tmp_path / "ok"), root=str(tmp_path / "ok"), value_kind="cpu",
                         symbols_by_file=_APP, read_lines=checkout_reader(tmp_path / "ok"))
    assert [s["function"] for s in ok.document["symbols"]] == ["second"]


@pytest.mark.parametrize("dirty", ["packages/p1/dist/index.mjs", "packages/p1/dist/index.mjs.map"])
def test_an_edited_inner_bundle_or_map_is_not_followed(tmp_path, dirty):
    _chain(tmp_path, 2)
    result = convert_profile(_facade_run(tmp_path), root=str(tmp_path), value_kind="cpu",
                             symbols_by_file=_APP, read_lines=checkout_reader(tmp_path),
                             dirty_paths=[dirty])
    assert result.document["skipped"] == {"not_indexed": 1}


def test_a_vendored_inner_source_ends_the_chain(tmp_path):
    # A map into node_modules stops there: the dependency is charged as a library.
    _chain(tmp_path, 2)
    outer = tmp_path / "packages/p0/dist/index.mjs.map"
    doc = json.loads(outer.read_text(encoding="utf-8"))
    doc["sources"] = ["../../../node_modules/dep/dist/index.mjs"]
    outer.write_text(json.dumps(doc), encoding="utf-8")
    _write_bundle(tmp_path, "node_modules/dep/dist/index.mjs",
                  json.loads((tmp_path / "packages/p1/dist/index.mjs.map").read_text()))
    result = convert_profile(_facade_run(tmp_path), root=str(tmp_path), value_kind="cpu",
                             symbols_by_file=_APP, read_lines=checkout_reader(tmp_path))
    assert result.document["symbols"] == []
    assert result.libraries == result.total > 0


def test_a_file_on_neither_side_is_not_read_from_disk(tmp_path):
    import subprocess

    from repowise.core.evidence import add

    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    (tmp_path / "a.js").write_text("x\n", encoding="utf-8")
    git("add", "a.js")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "one")
    (tmp_path / "untracked.js").write_text("y\n", encoding="utf-8")
    from_disk: set[str] = set()
    read = add._commit_reader(tmp_path, git("rev-parse", "HEAD"), from_disk)
    assert read("a.js")[0] == "x"
    assert read("untracked.js")[0] == "y"
    assert read("missing.js") is None
    # Only the file that was read from disk marks the run's maps as unchecked.
    assert from_disk == {"untracked.js"}


def _section(line, column, sources, mappings, names=()):
    return {"offset": {"line": line, "column": column},
            "map": {"version": 3, "sources": sources, "names": list(names), "mappings": mappings}}


def test_indexed_map_sections_lay_at_their_offsets():
    from repowise.core.evidence.source_maps import _decode, _position

    text = json.dumps({"version": 3, "sections": [
        _section(0, 0, ["a.ts"], "AAAA;AACA"),
        _section(2, 0, ["b.ts"], "AAAA,EAAE;AACA"),
    ]})
    lines = _decode(text, "dist/chunk.js.map")
    first = _position(1, 1, lines)
    assert (first.source, first.line, first.original_column) == ("dist/a.ts", 1, 1)
    assert (_position(2, 5, lines).source, _position(2, 5, lines).line) == ("dist/a.ts", 2)
    assert _position(3, 1, lines).source == "dist/b.ts"
    assert (_position(3, 3, lines).source, _position(3, 3, lines).original_column) == ("dist/b.ts", 3)
    assert (_position(4, 1, lines).source, _position(4, 1, lines).line) == ("dist/b.ts", 2)


def test_a_line_two_sections_share_is_unmapped():
    from repowise.core.evidence.source_maps import _decode, _position

    # b starts mid-line: a writer may count that column in other units than V8.
    lines = _decode(json.dumps({"version": 3, "sections": [
        _section(0, 0, ["a.ts"], "AAAA;AACA"),
        _section(1, 10, ["b.ts"], "AAAA;AACA"),
    ]}), "chunk.js.map")
    assert _position(1, 1, lines).source == "a.ts"
    assert _position(2, 1, lines) is None
    assert _position(2, 11, lines) is None
    assert _position(3, 1, lines).source == "b.ts"


def test_overlapping_sections_are_refused_and_empty_rows_past_the_next_start_are_not():
    from repowise.core.evidence.source_maps import _decode, _position

    with pytest.raises(EvidenceFormatError, match="overlap"):
        _decode(json.dumps({"version": 3, "sections": [
            _section(0, 0, ["a.ts"], "AAAA;AACA;AACA"),  # maps line 2, where b starts
            _section(1, 0, ["b.ts"], "AAAA"),
        ]}), "chunk.js.map")
    lines = _decode(json.dumps({"version": 3, "sections": [
        _section(0, 0, ["a.ts"], "AAAA;;"),
        _section(1, 0, ["b.ts"], "AAAA"),
    ]}), "chunk.js.map")
    assert _position(2, 1, lines).source == "b.ts"


def test_the_last_section_runs_to_the_bundles_end():
    from repowise.core.evidence.source_maps import _decode, _position

    text = json.dumps({"version": 3, "sections": [_section(0, 0, ["a.ts"], "A")]})
    lines = _decode(text, "chunk.js.map", widths=[10, 10, 10])
    assert _position(3, 1, lines) is None


@pytest.mark.parametrize("sections", [
    [{"offset": {"line": 0, "column": 0}, "url": "other.map"}],
    [_section(1, 0, ["a.ts"], "AAAA"), _section(0, 0, ["b.ts"], "AAAA")],
    [_section(0, 0, ["a.ts"], "AAAA"), _section(0, 0, ["b.ts"], "AAAA")],
    [{"offset": {"line": -1, "column": 0}, "map": {"version": 3, "sources": [], "mappings": ""}}],
    [{"offset": {"line": 0, "column": 0}, "map": {"version": 3, "sections": []}}],
    "nope",
])
def test_unusable_indexed_maps_are_refused(sections):
    from repowise.core.evidence.source_maps import _decode

    with pytest.raises(EvidenceFormatError, match="source map"):
        _decode(json.dumps({"version": 3, "sections": sections}), "chunk.js.map")


def test_a_profile_through_an_indexed_map_joins_the_original_file(bundle):
    root, data = bundle
    indexed = {"version": 3, "sections": [_section(0, 0, data["sources"], data["mappings"], data["names"])]}
    (root / "bundle.js.map").write_text(json.dumps(indexed))
    result = convert_profile(
        _run(root, "cpuprofile"), root=str(root), value_kind="cpu",
        symbols_by_file={"src/app.ts": [_sym("src/app.ts", "original", 1, 1, "function")]},
        read_lines=checkout_reader(root),
    )
    assert [s["path"] for s in result.document["symbols"]] == ["src/app.ts"]


def test_turbopack_sources_name_no_checkout_file():
    from repowise.core.evidence.source_maps import _decode, _position

    lines = _decode(json.dumps({"version": 3, "sections": [
        _section(0, 0, ["turbopack:///[turbopack]/nodejs/runtime/runtime-base.ts"], "AAAA"),
        _section(1, 0, ["../../src/lib/a.ts"], "AAAA"),
        _section(2, 0, ["../../public/x.json.%5Bjson%5D.cjs/turbopack%3A///public/x.json"], "AAAA"),
    ]}), ".next/server/chunks/x.js.map")
    assert _position(1, 1, lines).source == ".next/server/chunks/<turbopack module>"
    assert _position(2, 1, lines).source == ".next/src/lib/a.ts"
    assert _position(3, 1, lines).source == ".next/server/chunks/<turbopack module>"


def test_a_columnless_frame_on_a_sections_first_line_reads_its_one_mapping():
    from repowise.core.evidence.source_maps import _decode, _position

    lines = _decode(json.dumps({"version": 3, "sections": [
        _section(0, 0, ["a.ts"], "AAAA"), _section(1, 0, ["b.ts"], "AAAA"),
    ]}), "chunk.js.map")
    assert _position(2, None, lines).source == "b.ts"


def test_a_sections_unmapped_trailing_lines_stay_in_the_map():
    from repowise.core.evidence.source_maps import _decode, _position

    lines = _decode(json.dumps({"version": 3, "sections": [_section(0, 0, ["a.ts"], "AAAA;;;")]}),
                    "chunk.js.map")
    assert len(lines) == 4
    assert _position(4, 1, lines) is None


@pytest.mark.parametrize("offset", [(10**9, 0), (1, 11)])
def test_a_section_offset_outside_the_bundle_is_refused(offset):
    from repowise.core.evidence.source_maps import _decode

    text = json.dumps({"version": 3, "sections": [_section(*offset, ["a.ts"], "AAAA")]})
    with pytest.raises(EvidenceFormatError, match="outside the bundle"):
        _decode(text, "chunk.js.map", widths=[10, 10, 10])


@pytest.mark.parametrize(("line", "column", "starts"), [
    ("export async function GET(", 23, True),  # a function's parameter list
    ("export function withDateRange<T>(shape?: T) {", 8, True),  # at ``function``
    ("export function original() {}", 17, True),  # a function's own name
    ("  static async *handler(a) {", 17, True),  # a method's name after modifiers
    ("  const f = async (a) => a;", 13, True),
    ("  items.map(x => x.id);", 13, True),  # one bare arrow parameter
    ("  return hash(getAppSecret());", 15, False),  # a call: an inlined function's call site
    ("      : differenceInDays(endDate, startDate) <= 30", 9, False),
    ("  if (arr === undefined || arr === null) return [];", 42, False),
    ("short", 99, False),
])
def test_an_original_position_must_be_one_a_function_starts_at(line, column, starts):
    from repowise.core.evidence.source_maps import _starts_function_at

    assert _starts_function_at([line], 1, column) is starts


def test_a_frame_mapped_where_no_function_starts_stays_unjoined(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.ts").write_text("function original() {\n  return hash(inner());\n}\n", encoding="utf-8")
    (tmp_path / "bundle.js").write_text("function a() {}\n//# sourceMappingURL=bundle.js.map\n", encoding="utf-8")
    # The bundle's function maps onto the call ``hash(...)``, as a minifier's inlining can.
    data = {"version": 3, "sources": ["src/app.ts"], "names": [], "mappings": "AACY"}
    (tmp_path / "bundle.js.map").write_text(json.dumps(data), encoding="utf-8")
    result = convert_profile(
        _run(tmp_path, "cpuprofile"), root=str(tmp_path), value_kind="cpu",
        symbols_by_file={"src/app.ts": [_sym("src/app.ts", "original", 1, 3, "function")]},
        read_lines=checkout_reader(tmp_path),
    )
    assert result.document["symbols"] == []
    assert result.document["skipped"].get("not_indexed") == 1


def test_an_executing_position_maps_inside_its_function_and_keeps_its_name(tmp_path):
    # An error thrown inside original(): no function starts at the mapped position.
    from repowise.core.evidence.profile_formats.model import ProfileRun, Stack
    from repowise.core.evidence.source_maps import remap_profile
    from repowise.core.frame_resolver import ProfileFrame, resolve_frames

    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.ts").write_text(
        "function original() {\n  throw new Error('x');\n}\n", encoding="utf-8")
    (tmp_path / "bundle.js").write_text(
        "function a(){throw new Error('x')}\n//# sourceMappingURL=bundle.js.map\n",
        encoding="utf-8",
    )
    data = {"version": 3, "sources": ["src/app.ts"], "names": ["original", "Error"],
            "mappings": _mappings([[(0, 0, 0, 0, 0), (13, 0, 1, 2), (23, 0, 1, 12, 1)]])}
    (tmp_path / "bundle.js.map").write_text(json.dumps(data), encoding="utf-8")
    root = str(tmp_path).replace("\\", "/")
    frame = ProfileFrame(f"{root}/bundle.js", 1, "javascript", function="original", column=14)
    run = ProfileRun(frames=(frame,), stacks=(Stack((0,), 1.0, 1),), unit="samples")
    symbols = {"src/app.ts": [_sym("src/app.ts", "original", 1, 3, "function")]}
    read = checkout_reader(tmp_path)

    profile = remap_profile(run, root=root, read_lines=read)
    assert profile.frames[0].path.endswith("<unmapped position>")

    mapped = remap_profile(run, root=root, read_lines=read, executing=True)
    (placed,) = mapped.frames
    assert (placed.path, placed.line, placed.function) == (f"{root}/src/app.ts", 2, "original")
    res = resolve_frames(mapped.frames, root=root, symbols_by_file=symbols, read_lines=read,
                         executing=True)
    assert [r.symbol.name for r in res.resolved] == ["original"]
    # A minified name the map does not turn into the function's own never joins.
    minified = remap_profile(
        ProfileRun(frames=(ProfileFrame(f"{root}/bundle.js", 1, "javascript", function="a",
                                        column=14),), stacks=(Stack((0,), 1.0, 1),), unit="samples"),
        root=root, read_lines=read, executing=True,
    )
    assert resolve_frames(minified.frames, root=root, symbols_by_file=symbols, read_lines=read,
                          executing=True).skipped == {"second_signal_mismatch": 1}
    # At the ``Error`` token the map names ``Error``; the frame keeps its own name.
    at_token = remap_profile(
        ProfileRun(frames=(replace(frame, column=24),), stacks=(Stack((0,), 1.0, 1),), unit="samples"),
        root=root, read_lines=read, executing=True,
    )
    assert at_token.frames[0].function == "original"
    # A stale map pointing past the original line's end places nothing.
    stale = dict(data, mappings=_mappings([[(0, 0, 0, 0, 0), (13, 0, 1, 900)]]))
    (tmp_path / "bundle.js.map").write_text(json.dumps(stale), encoding="utf-8")
    past = remap_profile(run, root=root, read_lines=checkout_reader(tmp_path), executing=True)
    assert past.frames[0].path.endswith("<unmapped position>")


def test_an_error_frame_the_map_cannot_place_is_skipped_not_the_run(tmp_path):
    from repowise.core.evidence.profile_formats.model import ProfileRun, Stack
    from repowise.core.evidence.source_maps import remap_profile
    from repowise.core.frame_resolver import ProfileFrame

    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.ts").write_text("function f() {}\nfunction g() {}\n", encoding="utf-8")
    (tmp_path / "bundle.js").write_text(
        "function f(){}function g(){}\n//# sourceMappingURL=bundle.js.map\n", encoding="utf-8"
    )
    data = {"version": 3, "sources": ["src/app.ts"], "names": [],
            "mappings": _mappings([[(0, 0, 0, 0), (14, 0, 1, 0)]])}
    (tmp_path / "bundle.js.map").write_text(json.dumps(data), encoding="utf-8")
    root = str(tmp_path).replace("\\", "/")
    # No column on a line with two mapped segments: the map cannot say which.
    frame = ProfileFrame(f"{root}/bundle.js", 1, "javascript", function="f")
    run = ProfileRun(frames=(frame,), stacks=(Stack((0,), 1.0, 1),), unit="samples")
    with pytest.raises(EvidenceFormatError):
        remap_profile(run, root=root, read_lines=checkout_reader(tmp_path))
    mapped = remap_profile(run, root=root, read_lines=checkout_reader(tmp_path), executing=True)
    assert mapped.frames[0].path.endswith("<unmapped position>")


def test_a_column_past_the_end_of_the_bundles_line_places_nowhere(bundle):
    # bundle.js line 1 is ``function a() {}``: 15 columns. Before, column 40 took
    # the line's last mapped segment and joined it.
    from dataclasses import replace

    from repowise.core.evidence.source_maps import remap_profile

    root, _ = bundle
    run = _run(root, "speedscope")
    valid = remap_profile(run, root=str(root), read_lines=checkout_reader(root))
    assert valid.frames[0].path.endswith("src/app.ts")
    past = replace(run, frames=(replace(run.frames[0], column=40),))
    for executing in (False, True):
        mapped = remap_profile(past, root=str(root), read_lines=checkout_reader(root),
                               executing=executing)
        assert mapped.frames[0].path.endswith("<unmapped position>"), executing
    # The last column of the line still maps.
    last = replace(run, frames=(replace(run.frames[0], column=16),))
    kept = remap_profile(last, root=str(root), read_lines=checkout_reader(root), executing=True)
    assert kept.frames[0].path.endswith("src/app.ts")


def test_a_line_the_bundle_lacks_places_nowhere_and_its_line_end_still_maps(tmp_path):
    from repowise.core.evidence.profile_formats.model import ProfileRun, Stack
    from repowise.core.evidence.source_maps import remap_profile
    from repowise.core.frame_resolver import ProfileFrame

    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.ts").write_text("function f() {}\n", encoding="utf-8")
    # Line 1 empty (where a CommonJS wrapper starts), line 2 code; the map has a third row.
    (tmp_path / "bundle.js").write_text("\nfunction f(){}\n//# sourceMappingURL=bundle.js.map\n",
                                        encoding="utf-8")
    data = {"version": 3, "sources": ["src/app.ts"], "names": [],
            "mappings": _mappings([[(0, 0, 0, 0)], [(0, 0, 0, 0)], [], [], [(0, 0, 0, 0)]])}
    (tmp_path / "bundle.js.map").write_text(json.dumps(data), encoding="utf-8")
    root = str(tmp_path).replace("\\", "/")

    def mapped(line, column, executing):
        frame = ProfileFrame(f"{root}/bundle.js", line, "javascript", function="f", column=column)
        run = ProfileRun(frames=(frame,), stacks=(Stack((0,), 1.0, 1),), unit="samples")
        return remap_profile(run, root=root, read_lines=checkout_reader(tmp_path),
                             executing=executing).frames[0].path

    for executing in (False, True):
        assert mapped(1, 1, executing).endswith("src/app.ts")  # 0:0 on the empty line
        assert mapped(5, 1, executing).endswith("<unmapped position>")  # past the bundle's end



def test_line_separators_count_as_bundle_lines(tmp_path):
    # V8 and maps end a line at U+2028; a checkout reader does not split there.
    from repowise.core.evidence.profile_formats.model import ProfileRun, Stack
    from repowise.core.evidence.source_maps import remap_profile
    from repowise.core.frame_resolver import ProfileFrame

    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.ts").write_text("function f() {}\n", encoding="utf-8")
    (tmp_path / "bundle.js").write_text(
        "var s='  ';\nfunction f(){}\n//# sourceMappingURL=bundle.js.map\n",
        encoding="utf-8",
    )
    data = {"version": 3, "sources": ["src/app.ts"], "names": [],
            "mappings": _mappings([[], [], [], [(0, 0, 0, 0)]])}
    (tmp_path / "bundle.js.map").write_text(json.dumps(data), encoding="utf-8")
    root = str(tmp_path).replace("\\", "/")
    frame = ProfileFrame(f"{root}/bundle.js", 4, "javascript", function="f", column=1)
    run = ProfileRun(frames=(frame,), stacks=(Stack((0,), 1.0, 1),), unit="samples")
    for executing in (False, True):
        mapped = remap_profile(run, root=root, read_lines=checkout_reader(tmp_path),
                               executing=executing)
        assert mapped.frames[0].path.endswith("src/app.ts"), executing


def test_a_columnless_frame_on_a_row_the_bundle_lacks_places_nowhere(tmp_path):
    from repowise.core.evidence.profile_formats.model import ProfileRun, Stack
    from repowise.core.evidence.source_maps import remap_profile
    from repowise.core.frame_resolver import ProfileFrame

    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.ts").write_text("function f() {}\nfunction g() {}\n", encoding="utf-8")
    (tmp_path / "bundle.js").write_text("f()\n//# sourceMappingURL=bundle.js.map\n", encoding="utf-8")
    data = {"version": 3, "sources": ["src/app.ts"], "names": [],
            "mappings": _mappings([[], [], [], [], [(0, 0, 0, 0), (14, 0, 1, 0)]])}
    (tmp_path / "bundle.js.map").write_text(json.dumps(data), encoding="utf-8")
    root = str(tmp_path).replace("\\", "/")
    frame = ProfileFrame(f"{root}/bundle.js", 5, "javascript", function="f")
    run = ProfileRun(frames=(frame,), stacks=(Stack((0,), 1.0, 1),), unit="samples")
    mapped = remap_profile(run, root=root, read_lines=checkout_reader(tmp_path))
    assert mapped.frames[0].path.endswith("<unmapped position>")
