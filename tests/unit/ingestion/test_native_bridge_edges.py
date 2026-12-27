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
