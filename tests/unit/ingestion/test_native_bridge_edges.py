"""Foreign-function declarations bind to the in-repo C/C++ definitions their ABI names."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from repowise.core.ingestion.framework_edges.native_bridges import _jni_mangle, _param_token
from repowise.core.pipeline.incremental import build_repo_graph

_NATIVE_INVOKE = """\
using System;
using System.Runtime.InteropServices;
namespace Engine.Interop {
  static class NativeInvoke {
    const string Lib = "engine_native";
    [DllImport(Lib, EntryPoint = "enAudioCreate", CallingConvention = CallingConvention.Cdecl)]
    public static extern IntPtr CreateAudio(int rate);
    [DllImport("engine_native"), SuppressUnmanagedCodeSecurity]
    public static extern void enAudioDestroy(IntPtr p);
    [LibraryImport("engine_native")]
    internal static partial int enFontRaster(IntPtr p);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern int MessageBoxW(IntPtr h, string text, string caption, uint type);
    [DllImport("engine_native", EntryPoint = Names.Lookup)]
    public static extern void Lookup();
    [DllImport("engine_native")]
    public static extern void enMissing();
  }
}
"""

_PINVOKE_TREE = {
    "managed/NativeInvoke.cs": _NATIVE_INVOKE,
    "native/audio_xaudio.cpp": (
        'extern "C" {\n'
        "void* enAudioCreate(int rate) { return 0; }\n"
        "void enAudioDestroy(void* p) {}\n"
        "}\n"
    ),
    # ``extern "C"`` around a namespace keeps C linkage for what it holds.
    "native/audio_openal.cpp": (
        'extern "C" {\nnamespace openal {\nvoid* enAudioCreate(int rate) { return 0; }\n}\n}\n'
    ),
    "native/font.h": 'extern "C" int enFontRaster(void* p);\n',
    "native/font.cpp": '#include "font.h"\nint enFontRaster(void* p) { return 1; }\n',
    # A repo shim that shares an OS export's name is not what user32 loads.
    "native/dialogs.cpp": "int MessageBoxW(void* h, const wchar_t* t, const wchar_t* c, unsigned u) { return 0; }\n",
    "native/lookup.cpp": "void Lookup() {}\n",
}

_JAVA_LIB = """\
package org.my_engine.core;

public class EngineLib {
    public static native void on_resize(int width, int height);
    public native int step(int frames);
    public native int step(String scene, int[] layers);
    static class Input { native void poll(); }
}
"""

_KOTLIN_UTILS = """\
package org.my_engine.core

object EditorUtils {
    @JvmStatic
    external fun runScene(scene: String, args: Array<String>)
}
"""

_KOTLIN_TOP_LEVEL = """\
package org.my_engine.core

external fun nativeVersion(): Int
"""

_JNI_TREE = {
    "java/src/org/my_engine/core/EngineLib.java": _JAVA_LIB,
    "java/src/org/my_engine/core/EditorUtils.kt": _KOTLIN_UTILS,
    "java/src/org/my_engine/core/version.kt": _KOTLIN_TOP_LEVEL,
    "platform/android/jni_glue.cpp": (
        "#include <jni.h>\n"
        'extern "C" {\n'
        "JNIEXPORT void JNICALL Java_org_my_1engine_core_EngineLib_on_1resize"
        "(JNIEnv* env, jclass c, jint w, jint h) {}\n"
        "JNIEXPORT jint JNICALL Java_org_my_1engine_core_EngineLib_step__I"
        "(JNIEnv* env, jobject o, jint f) { return 0; }\n"
        "JNIEXPORT jint JNICALL Java_org_my_1engine_core_EngineLib_step__Ljava_lang_String_2_3I"
        "(JNIEnv* env, jobject o, jstring s, jintArray l) { return 0; }\n"
        "JNIEXPORT void JNICALL Java_org_my_1engine_core_EngineLib_00024Input_poll"
        "(JNIEnv* env, jobject o) {}\n"
        "JNIEXPORT void JNICALL Java_org_my_1engine_core_EditorUtils_runScene"
        "(JNIEnv* env, jclass c, jstring s, jobjectArray a) {}\n"
        "JNIEXPORT jint JNICALL Java_org_my_1engine_core_VersionKt_nativeVersion"
        "(JNIEnv* env, jclass c) { return 1; }\n"
        "JNIEXPORT void JNICALL Java_org_other_EngineLib_on_1resize"
        "(JNIEnv* env, jclass c, jint w, jint h) {}\n"
        "}\n"
    ),
}


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _build(root: Path, **kwargs: Any) -> Any:
    return build_repo_graph(root, [], collect_sources=True, **kwargs)[2]


def _bridges(graph: Any) -> dict[tuple[str, str], dict]:
    return {
        (u, v): d
        for u, v, d in graph.edges(data=True)
        if str(d.get("hint_source", "")).startswith("native_bridge:")
    }


def test_pinvoke_binds_entry_points_and_method_names_to_every_definition(tmp_path: Path) -> None:
    _write(tmp_path, _PINVOKE_TREE)
    graph = _build(tmp_path).graph()
    decl = "managed/NativeInvoke.cs::NativeInvoke::"
    assert set(_bridges(graph)) == {
        (decl + "CreateAudio", "native/audio_xaudio.cpp::enAudioCreate"),
        (decl + "CreateAudio", "native/audio_openal.cpp::enAudioCreate"),
        (decl + "enAudioDestroy", "native/audio_xaudio.cpp::enAudioDestroy"),
        (decl + "enFontRaster", "native/font.cpp::enFontRaster"),
    }
    edge = graph.edges[decl + "CreateAudio", "native/audio_openal.cpp::enAudioCreate"]
    assert edge["edge_type"] == "framework_binds"
    assert edge["confidence"] == 0.90
    assert edge["hint_source"] == "native_bridge:pinvoke"
    file_edge = graph.edges["managed/NativeInvoke.cs", "native/audio_xaudio.cpp"]
    assert file_edge["edge_type"] == "framework"
    assert file_edge["imported_names"] == ["enAudioCreate", "enAudioDestroy"]


def test_pinvoke_skips_system_libraries_and_unresolvable_entry_points(tmp_path: Path) -> None:
    _write(tmp_path, _PINVOKE_TREE)
    graph = _build(tmp_path).graph()
    targets = {v for _u, v in _bridges(graph)}
    assert "native/dialogs.cpp::MessageBoxW" not in targets
    assert "native/lookup.cpp::Lookup" not in targets
    assert not graph.has_edge("managed/NativeInvoke.cs", "native/dialogs.cpp")


def test_jni_natives_bind_by_spec_mangling(tmp_path: Path) -> None:
    _write(tmp_path, _JNI_TREE)
    graph = _build(tmp_path).graph()
    lib = "java/src/org/my_engine/core/EngineLib.java::"
    glue = "platform/android/jni_glue.cpp::Java_org_my_1engine_core_"
    bridges = _bridges(graph)
    assert set(bridges) == {
        (lib + "EngineLib::on_resize", glue + "EngineLib_on_1resize"),
        # Each overload binds its own ``__signature`` export, not both.
        (lib + "EngineLib::step#1", glue + "EngineLib_step__I"),
        (lib + "EngineLib::step#2", glue + "EngineLib_step__Ljava_lang_String_2_3I"),
        (lib + "Input::poll", glue + "EngineLib_00024Input_poll"),
        (
            "java/src/org/my_engine/core/EditorUtils.kt::EditorUtils::runScene",
            glue + "EditorUtils_runScene",
        ),
        ("java/src/org/my_engine/core/version.kt::nativeVersion", glue + "VersionKt_nativeVersion"),
    }
    assert {d["hint_source"] for d in bridges.values()} == {"native_bridge:jni"}


@pytest.mark.parametrize(
    ("name", "mangled"),
    [("org.a_b.C", "org_a_1b_C"), ("Outer$Inner", "Outer_00024Inner"), ("café", "caf_000e9")],
)
def test_jni_mangle_follows_the_spec(name: str, mangled: str) -> None:
    assert _jni_mangle(name) == mangled


@pytest.mark.parametrize(
    ("param", "kotlin", "token"),
    [
        ("long n", False, "J"),
        ("Long n", False, "Long"),
        ("final @NonNull String[] names", False, "[String"),
        ("String ...names", False, "[String"),
        ("int values[]", False, "[I"),
        ("n: Int", True, "I"),
        ("n: Int?", True, "Integer"),
        ("values: Array<Int>", True, "[Integer"),
        ("values: Array<out Any>", True, "[Object"),
        ("values: IntArray", True, "[I"),
        ("vararg values: Int", True, "[I"),
    ],
)
def test_overload_keys_read_parameters_as_the_compiler_erases_them(
    param: str, kotlin: bool, token: str
) -> None:
    assert _param_token(param, kotlin) == token


def test_jni_signed_exports_bind_only_their_own_overload(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "src/org/demo/Codec.java": (
                "package org.demo;\n"
                "public class Codec {\n"
                "    public native int run(int n);\n"
                "    public native int run(String s);\n"
                "    public static native void _reset();\n"
                "}\n"
            ),
            "jni/codec.cpp": (
                'extern "C" {\n'
                "int Java_org_demo_Codec_run__I(void* env, void* self, int n) { return n; }\n"
                "void Java_org_demo_Codec__1reset(void* env, void* cls) {}\n"
                "}\n"
            ),
        },
    )
    graph = _build(tmp_path).graph()
    assert set(_bridges(graph)) == {
        ("src/org/demo/Codec.java::Codec::run#1(int)", "jni/codec.cpp::Java_org_demo_Codec_run__I"),
        ("src/org/demo/Codec.java::Codec::_reset", "jni/codec.cpp::Java_org_demo_Codec__1reset"),
    }


def test_pinvoke_reads_a_same_file_library_constant_and_skips_internal_linkage(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        {
            "managed/Os.cs": (
                "using System.Runtime.InteropServices;\n"
                "static class Os {\n"
                '  const string Kernel = "kernel32.dll";\n'
                "  [DllImport(Kernel)] public static extern uint GetTickCount();\n"
                '  [DllImport("engine_native", EntryPoint = @"enTick")] public static extern uint Tick();\n'
                '  [DllImport("engine_native")] public static extern int enHidden();\n'
                "}\n"
            ),
            "native/os_shim.cpp": (
                'extern "C" unsigned GetTickCount() { return 0; }\n'
                'extern "C" unsigned enTick() { return 1; }\n'
                "static int enHidden() { return 2; }\n"
            ),
        },
    )
    graph = _build(tmp_path).graph()
    assert set(_bridges(graph)) == {("managed/Os.cs::Os::Tick", "native/os_shim.cpp::enTick")}


def _seed_rows(builder: Any) -> dict[str, list]:
    from repowise.core.pipeline.incremental.resolution_cache import save_resolutions

    index_dir = Path(builder._repo_path) / ".repowise"
    index_dir.mkdir(exist_ok=True)
    save_resolutions(
        index_dir,
        builder._parsed_files.values(),
        builder.import_resolutions,
        builder._source_map,
        engine_reads=builder.engine_reads,
    )
    graph = builder.graph()
    return {
        "nodes": [(n, dict(a)) for n, a in graph.nodes(data=True)],
        "edges": [(u, v, dict(a)) for u, v, a in graph.edges(data=True)],
    }


def _bridge_rows(builder: Any) -> set[tuple]:
    graph = builder.graph()
    rows = {
        (u, v, d["edge_type"], d.get("confidence"), d["hint_source"])
        for (u, v), d in _bridges(graph).items()
    }
    files = {
        (u, v, tuple(d["imported_names"]))
        for u, v, d in graph.edges(data=True)
        if d.get("edge_type") == "framework"
    }
    return rows | files


@pytest.mark.parametrize(
    ("rel", "old", "new", "lost"),
    [
        pytest.param(
            "native/audio_openal.cpp", "return 0;", "return 1;", None, id="native-body-edit"
        ),
        pytest.param(
            "managed/NativeInvoke.cs", "int rate);", "int hz);", None, id="managed-decl-edit"
        ),
        pytest.param(
            "native/audio_openal.cpp",
            "void* enAudioCreate(int rate) { return 0; }",
            "static int unrelated() { return 0; }",
            "native/audio_openal.cpp::enAudioCreate",
            id="native-definition-removed",
        ),
    ],
)
def test_an_update_gives_the_bridge_edges_of_a_full_build(
    tmp_path: Path, rel: str, old: str, new: str, lost: str | None
) -> None:
    tree = tmp_path / "repo"
    _write(tree, _PINVOKE_TREE)
    seed = _seed_rows(_build(tree))
    text = _PINVOKE_TREE[rel]
    assert old in text
    (tree / rel).write_text(text.replace(old, new), encoding="utf-8")

    updated = _build(tree, seed_edges=seed, patch_requested=True)
    shutil.copytree(tree, tmp_path / "full", ignore=shutil.ignore_patterns(".repowise"))
    full = _build(tmp_path / "full")

    # A native edit patches; the declaration edit changes the file's surface.
    assert updated.patch_plan.eligible == rel.endswith(".cpp"), updated.patch_plan.reason
    assert _bridge_rows(updated) == _bridge_rows(full)
    targets = {v for _u, v in _bridges(updated.graph())}
    assert len(targets) == (3 if lost else 4)
    assert lost not in targets


def test_dead_code_reads_a_bound_native_function_as_used(tmp_path: Path) -> None:
    from repowise.core.analysis.dead_code import DeadCodeAnalyzer

    files = dict(_PINVOKE_TREE)
    files["managed/Program.cs"] = (
        "namespace Engine.Interop {\n"
        "  static class Program {\n"
        "    static void Main() { NativeInvoke.CreateAudio(48000); }\n"
        "  }\n"
        "}\n"
    )
    _write(tmp_path, files)
    graph = _build(tmp_path).graph()
    report = DeadCodeAnalyzer(graph).analyze({"detect_zombie_packages": False})
    flagged = {(f.file_path, f.symbol_name) for f in report.findings}
    assert not {p for p, _ in flagged} & {"native/audio_openal.cpp", "native/audio_xaudio.cpp"}


def test_a_namespaced_function_or_a_malformed_jni_name_binds_nothing(tmp_path: Path) -> None:
    """Neither stops the pass: the plain C export beside them still binds."""
    _write(
        tmp_path,
        {
            "managed/Engine.cs": (
                "using System.Runtime.InteropServices;\n"
                "static class Engine {\n"
                '  [DllImport("engine")] public static extern int Tick();\n'
                "}\n"
            ),
            "native/engine.c": "int Tick(void) { return 1; }\n",
            "native/internal.cpp": "namespace internal {\nint Tick() { return 2; }\n}\n",
            "native/odd.cpp": 'extern "C" int Java_tool__Lfoo_0oops_2(void) { return 0; }\n',
            "src/Client.java": "public class Client { void run() {} }\n",
        },
    )
    graph = _build(tmp_path).graph()
    assert set(_bridges(graph)) == {("managed/Engine.cs::Engine::Tick", "native/engine.c::Tick")}


_RUST_HINT = "native_bridge:rust_export"


def _manifest(name: str = "counter", types: str = '"staticlib"', lib: str = "", more: str = "") -> str:
    crate_type = f"crate-type = [{types}]\n" if types else ""
    return f'[package]\nname = "{name}"\nversion = "0.1.0"\n\n[lib]\n{crate_type}{lib}\n{more}'


def _export(name: str, attr: str = "#[no_mangle]", abi: str = 'extern "C"') -> str:
    return f"{attr}\npub {abi} fn {name}() -> i32 {{ 1 }}\n"


def _header(*names: str) -> str:
    return "".join(f"int {name}(void);\n" for name in names)


def _map(module: str = "CCounter", header: str = "Counter.h", links: tuple[str, ...] = ()) -> str:
    written = "".join(f"    link {link}\n" for link in links)
    return f'module {module} {{\n    header "{header}"\n{written}    export *\n}}\n'


def _crate(
    folder: str = "rs/",
    names: tuple[str, ...] = ("shared",),
    package: str = "counter",
) -> dict[str, str]:
    return {
        f"{folder}Cargo.toml": _manifest(package),
        f"{folder}src/lib.rs": "".join(_export(n) for n in names),
    }


def _apple(
    *names: str, module: str = "CCounter", folder: str = "apple/", links: tuple[str, ...] = ()
) -> dict[str, str]:
    return {
        f"{folder}module.modulemap": _map(module, links=links),
        f"{folder}Counter.h": _header(*names),
    }


def _rust_edges(graph: Any) -> set[tuple[str, str]]:
    return {pair for pair, d in _bridges(graph).items() if d["hint_source"] == _RUST_HINT}


def _bound(tmp_path: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    _write(tmp_path, files)
    return _rust_edges(_build(tmp_path).graph())


def _edge(name: str, header: str = "apple/Counter.h", source: str = "rs/src/lib.rs") -> tuple:
    return (f"{header}::{name}", f"{source}::{name}")


_ISSUE_TREE = {
    "Cargo.toml": _manifest(),
    "src/lib.rs": (
        "pub struct Counter { value: i32 }\n"
        "#[no_mangle]\n"
        'pub extern "C" fn counter_next(counter: *mut Counter) -> i32 { 1 }\n'
    ),
    "include/Counter.h": (
        "typedef struct Counter Counter;\nint counter_next(Counter *counter);\n"
    ),
    "include/module.modulemap": _map(links=('"counter"',)),
    "App/App.swift": (
        "import CCounter\n"
        "func advance(_ counter: OpaquePointer) -> Int32 {\n"
        "    return counter_next(counter)\n"
        "}\n"
    ),
}


def test_a_swift_call_goes_on_from_the_header_to_the_rust_export(tmp_path: Path) -> None:
    _write(tmp_path, _ISSUE_TREE)
    graph = _build(tmp_path).graph()
    declaration, export = "include/Counter.h::counter_next", "src/lib.rs::counter_next"
    assert graph.edges["App/App.swift::advance", declaration]["edge_type"] == "calls"
    assert _rust_edges(graph) == {(declaration, export)}
    edge = graph.edges[declaration, export]
    assert edge["edge_type"] == "framework_binds"
    assert edge["confidence"] == 0.90
    assert edge["imported_names"] == ["counter_next"]
    file_edge = graph.edges["include/Counter.h", "src/lib.rs"]
    assert file_edge["edge_type"] == "framework"
    assert file_edge["imported_names"] == ["counter_next"]


def test_export_name_is_on_the_symbol_edge_and_the_rust_name_on_the_file_edge(
    tmp_path: Path,
) -> None:
    files = {
        "rs/Cargo.toml": _manifest(),
        "rs/src/lib.rs": _export("rust_name", '#[export_name = "abi_name"]'),
        **_apple("abi_name", "rust_name"),
    }
    _write(tmp_path, files)
    graph = _build(tmp_path).graph()
    pair = ("apple/Counter.h::abi_name", "rs/src/lib.rs::rust_name")
    assert _rust_edges(graph) == {pair}
    assert graph.edges[pair]["imported_names"] == ["abi_name"]
    assert graph.edges["apple/Counter.h", "rs/src/lib.rs"]["imported_names"] == ["rust_name"]


@pytest.mark.parametrize(
    ("source", "symbol"),
    [
        pytest.param(_export("shared"), "shared", id="no_mangle"),
        pytest.param(_export("shared", "#[unsafe(no_mangle)]"), "shared", id="unsafe-no_mangle"),
        pytest.param(_export("other", '#[export_name = "shared"]'), "other", id="export_name"),
        pytest.param(
            _export("other", '#[unsafe(export_name = "shared")]'), "other", id="unsafe-export_name"
        ),
        pytest.param(_export("shared", abi="extern"), "shared", id="bare-extern"),
        pytest.param(_export("shared", abi='unsafe extern "C"'), "shared", id="unsafe-extern"),
        pytest.param(f"mod ffi {{\n{_export('shared')}}}\n", "ffi::shared", id="inside-a-module"),
        pytest.param(
            '#[no_mangle]\n#[inline(never)]\npub extern "C" fn shared(\n    value: i32,\n) -> i32 {\n'
            "    value\n}\n",
            "shared",
            id="more-attributes-and-lines",
        ),
    ],
)
def test_each_way_of_writing_an_export_binds(tmp_path: Path, source: str, symbol: str) -> None:
    files = {"rs/Cargo.toml": _manifest(), "rs/src/lib.rs": source, **_apple("shared")}
    found = _bound(tmp_path, files)
    assert len(found) == 1, found
    declaration, export = next(iter(found))
    assert declaration == "apple/Counter.h::shared"
    assert export.startswith("rs/src/lib.rs::")
    assert export.endswith(symbol.rsplit("::", 1)[-1])


_CONTROL = _export("control")


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param({"rs/src/lib.rs": 'pub extern "C" fn shared() {}\n'}, id="mangled"),
        pytest.param({"rs/src/lib.rs": _export("shared", abi='extern "system"')}, id="system-abi"),
        pytest.param({"rs/src/lib.rs": _export("shared", abi='extern "C-unwind"')}, id="c-unwind"),
        pytest.param({"rs/src/lib.rs": _export("shared", abi="")}, id="rust-abi"),
        pytest.param(
            {"rs/src/lib.rs": _export("shared", "#[cfg_attr(unix, no_mangle)]")}, id="cfg_attr"
        ),
        pytest.param(
            {"rs/src/lib.rs": f"#[cfg(test)]\nmod tests {{\n{_export('shared')}}}\n"},
            id="cfg-test",
        ),
        pytest.param(
            {"rs/src/lib.rs": "".join(f"#[cfg({os})]\n{_export('shared')}" for os in ("unix", "windows"))},
            id="two-cfg-variants",
        ),
        pytest.param({"rs/src/main.rs": _export("shared")}, id="main-rs"),
        pytest.param({"rs/src/bin/tool.rs": _export("shared")}, id="src-bin"),
        pytest.param({"rs/examples/demo.rs": _export("shared")}, id="examples"),
        pytest.param({"rs/benches/bench.rs": _export("shared")}, id="benches"),
        pytest.param({"rs/tests/it.rs": _export("shared")}, id="tests"),
        pytest.param(
            {
                "rs/Cargo.toml": _manifest(more='[[bin]]\nname = "cli"\npath = "src/cli.rs"\n'),
                "rs/src/cli.rs": _export("shared"),
            },
            id="declared-bin-target",
        ),
        pytest.param(
            {"rs/src/lib.rs": _export("shared"), "c/shared.c": "int shared(void) { return 2; }\n"},
            id="competing-c",
        ),
        pytest.param(
            {
                "rs/src/lib.rs": _export("shared"),
                "c/shared.cpp": 'extern "C" int shared(void) { return 2; }\n',
            },
            id="competing-cpp",
        ),
        pytest.param(
            {"rs/src/lib.rs": _export("shared"), "c/shared.m": "int shared(void) { return 2; }\n"},
            id="competing-objc",
        ),
    ],
)
def test_what_is_no_rust_export_stays_unlinked(tmp_path: Path, extra: dict[str, str]) -> None:
    files = {"rs/Cargo.toml": _manifest(), **_apple("shared", "control"), **extra}
    files["rs/src/lib.rs"] = _CONTROL + files.get("rs/src/lib.rs", "")
    assert _bound(tmp_path, files) == {_edge("control")}


def test_a_competing_definition_blocks_the_export_even_with_a_link(tmp_path: Path) -> None:
    files = {
        **_crate(names=("shared", "control")),
        **_apple("shared", "control", links=('"counter"',)),
        "c/shared.c": "int shared(void) { return 2; }\n",
    }
    assert _bound(tmp_path, files) == {_edge("control")}


@pytest.mark.parametrize(
    "other",
    [
        pytest.param({"c/shared.c": "static int shared(void) { return 2; }\n"}, id="static"),
        pytest.param({"tests/shared_test.c": "int shared(void) { return 2; }\n"}, id="test-file"),
    ],
)
def test_a_c_definition_nothing_can_link_does_not_compete(
    tmp_path: Path, other: dict[str, str]
) -> None:
    assert _bound(tmp_path, {**_crate(), **_apple("shared"), **other}) == {_edge("shared")}


@pytest.mark.parametrize(
    ("types", "binds"),
    [
        ('crate-type = ["staticlib"]', True),
        ('crate-type = ["cdylib"]', True),
        ('crate-type = ["rlib", "cdylib"]', True),
        ('crate_type = ["staticlib"]', True),
        ('crate-type = ["rlib"]', False),
        ('crate-type = ["lib"]', False),
        ("", False),
    ],
)
def test_only_a_static_or_dynamic_library_exports(tmp_path: Path, types: str, binds: bool) -> None:
    files = {
        "Cargo.toml": f'[package]\nname = "counter"\n[lib]\n{types}\n',
        "src/lib.rs": _export("shared"),
        **_apple("shared"),
    }
    assert _bound(tmp_path, files) == ({_edge("shared", source="src/lib.rs")} if binds else set())


def test_a_header_no_map_exposes_stays_unlinked(tmp_path: Path) -> None:
    files = {
        **_crate(names=("shared", "control")),
        **_apple("control"),
        "apple/Hidden.h": _header("shared"),
    }
    assert _bound(tmp_path, files) == {_edge("control")}


def test_a_header_a_mapped_header_includes_is_exposed(tmp_path: Path) -> None:
    files = {
        **_crate(),
        "apple/module.modulemap": _map(header="Umbrella.h"),
        "apple/Umbrella.h": '#include "Counter.h"\n',
        "apple/Counter.h": _header("shared"),
    }
    assert _bound(tmp_path, files) == {_edge("shared")}


def _two_crates() -> dict[str, str]:
    return {**_crate("a/", package="alpha"), **_crate("b/", package="beta")}


def test_each_module_binds_the_crate_it_links(tmp_path: Path) -> None:
    files = {
        **_two_crates(),
        **_apple("shared", module="CAlpha", folder="x/", links=('"alpha"',)),
        **_apple("shared", module="CBeta", folder="y/", links=('"beta"',)),
    }
    assert _bound(tmp_path, files) == {
        _edge("shared", "x/Counter.h", "a/src/lib.rs"),
        _edge("shared", "y/Counter.h", "b/src/lib.rs"),
    }


def test_each_header_binds_the_crate_around_it(tmp_path: Path) -> None:
    files = {
        **_two_crates(),
        **_apple("shared", module="CAlpha", folder="a/include/"),
        **_apple("shared", module="CBeta", folder="b/include/"),
    }
    assert _bound(tmp_path, files) == {
        _edge("shared", "a/include/Counter.h", "a/src/lib.rs"),
        _edge("shared", "b/include/Counter.h", "b/src/lib.rs"),
    }


def test_two_crates_and_neither_signal_bind_nothing(tmp_path: Path) -> None:
    files = {
        **_crate("a/", ("shared", "control"), "alpha"),
        **_crate("b/", package="beta"),
        **_apple("shared", "control"),
    }
    assert _bound(tmp_path, files) == {_edge("control", source="a/src/lib.rs")}


@pytest.mark.parametrize(
    ("first", "second", "linked"),
    [
        pytest.param((), (), set(), id="neither-links"),
        pytest.param(('"counter"',), (), {"x"}, id="one-links"),
        pytest.param(('"counter"',), ('"counter"',), {"x", "y"}, id="both-link"),
    ],
)
def test_an_unrelated_module_claiming_the_same_function(
    tmp_path: Path, first: tuple[str, ...], second: tuple[str, ...], linked: set[str]
) -> None:
    files = {
        **_crate(),
        **_apple("shared", module="One", folder="x/", links=first),
        **_apple("shared", module="Two", folder="y/", links=second),
    }
    assert _bound(tmp_path, files) == {_edge("shared", f"{f}/Counter.h") for f in linked}


def test_a_header_in_the_crate_and_an_unrelated_one_outside_bind_nothing(tmp_path: Path) -> None:
    files = {
        **_crate(),
        **_apple("shared", module="Inside", folder="rs/include/"),
        **_apple("shared", module="Outside"),
    }
    assert _bound(tmp_path, files) == set()


def test_copies_of_one_module_all_bind(tmp_path: Path) -> None:
    folders = ("Lib.xcframework/ios/Headers/", "Lib.xcframework/macos/Headers/")
    files = _crate()
    for folder in folders:
        files |= _apple("shared", folder=folder)
    assert _bound(tmp_path, files) == {_edge("shared", f"{f}Counter.h") for f in folders}


@pytest.mark.parametrize(
    ("links", "binds"),
    [
        pytest.param((), False, id="unlinked"),
        pytest.param(('"counter"',), True, id="linked"),
    ],
)
def test_a_rust_file_no_crate_owns_blocks_the_sole_exporter(
    tmp_path: Path, links: tuple[str, ...], binds: bool
) -> None:
    files = {**_crate(), **_apple("shared", links=links), "loose/helper.rs": _export("shared")}
    assert _bound(tmp_path, files) == ({_edge("shared")} if binds else set())


@pytest.mark.parametrize(
    ("links", "binds"),
    [
        pytest.param(('"nothing_here"',), False, id="names-no-crate"),
        pytest.param(('framework "Foundation"',), True, id="framework"),
        pytest.param(('"c++"',), True, id="cxx"),
        pytest.param(('"resolv"',), True, id="resolv"),
        pytest.param(('"z"', '"counter"', '"sqlite3"'), True, id="system-beside-own"),
        pytest.param(('"nothing_here"', '"c++"'), False, id="unknown-beside-system"),
    ],
)
def test_what_a_link_says_about_the_library(
    tmp_path: Path, links: tuple[str, ...], binds: bool
) -> None:
    files = {**_crate(), **_apple("shared", links=links)}
    assert _bound(tmp_path, files) == ({_edge("shared")} if binds else set())


def test_a_link_in_a_submodule_counts_for_its_module(tmp_path: Path) -> None:
    files = {
        **_two_crates(),
        "apple/module.modulemap": (
            'module CCounter {\n    header "Counter.h"\n'
            '    module Inner {\n        link "beta"\n    }\n}\n'
        ),
        "apple/Counter.h": _header("shared"),
    }
    assert _bound(tmp_path, files) == {_edge("shared", source="b/src/lib.rs")}


@pytest.mark.parametrize(("link", "binds"), [("real_name", True), ("pkg_name", False)])
def test_the_library_name_beats_the_package_name(tmp_path: Path, link: str, binds: bool) -> None:
    files = {
        "rs/Cargo.toml": _manifest("pkg-name", lib='name = "real_name"\n'),
        "rs/src/lib.rs": _export("shared"),
        **_apple("shared", links=(f'"{link}"',)),
    }
    assert _bound(tmp_path, files) == ({_edge("shared")} if binds else set())


def test_a_hyphenated_package_is_linked_with_underscores(tmp_path: Path) -> None:
    files = {**_crate(package="my-ffi"), **_apple("shared", links=('"my_ffi"',))}
    assert _bound(tmp_path, files) == {_edge("shared")}


@pytest.mark.parametrize(
    ("files", "source"),
    [
        pytest.param(
            {"Cargo.toml": _manifest(), "src/lib.rs": _export("shared")},
            "src/lib.rs",
            id="root-crate-with-include",
        ),
        pytest.param(
            {"Cargo.toml": _manifest(lib='path = "lib.rs"\n'), "lib.rs": _export("shared")},
            "lib.rs",
            id="root-crate-with-lib-path",
        ),
        pytest.param(
            {
                "Cargo.toml": '[package]\nname = "app"\n',
                "src/lib.rs": "pub fn app() {}\n",
                **_crate("ffi/", package="app-ffi"),
            },
            "ffi/src/lib.rs",
            id="unlisted-beside-a-root-manifest",
        ),
    ],
)
def test_where_a_crate_sits_does_not_hide_its_exports(
    tmp_path: Path, files: dict[str, str], source: str
) -> None:
    tree = {**files, **_apple("shared", folder="include/")}
    assert _bound(tmp_path, tree) == {_edge("shared", "include/Counter.h", source)}


def test_dead_code_reads_a_bound_rust_export_as_used(tmp_path: Path) -> None:
    from repowise.core.analysis.dead_code import DeadCodeAnalyzer

    _write(tmp_path, _ISSUE_TREE)
    graph = _build(tmp_path).graph()
    report = DeadCodeAnalyzer(graph).analyze({"detect_zombie_packages": False})
    assert "counter_next" not in {f.symbol_name for f in report.findings}
    assert graph.in_degree("src/lib.rs::counter_next") > 1


def test_the_rust_pass_leaves_pinvoke_and_jni_edges_as_they_were(tmp_path: Path) -> None:
    _write(tmp_path / "alone", {**_PINVOKE_TREE, **_JNI_TREE})
    alone = _bridges(_build(tmp_path / "alone").graph())
    _write(tmp_path / "both", {**_PINVOKE_TREE, **_JNI_TREE, **_crate(), **_apple("shared")})
    both = _bridges(_build(tmp_path / "both").graph())
    assert {pair: d for pair, d in both.items() if d["hint_source"] != _RUST_HINT} == alone
    assert _edge("shared") in both
