"""Tauri frontend invoke() to Rust #[tauri::command] framework edges."""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder


def _write(repo: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return repo


def _build(repo: Path):
    builder = GraphBuilder(repo)
    parser = ASTParser()
    source_map: dict[str, bytes] = {}
    for fi in FileTraverser(repo).traverse():
        src = Path(fi.abs_path).read_bytes()
        builder.add_file(parser.parse_file(fi, src))
        source_map[fi.path] = src
    builder.set_source_map(source_map)
    builder.build()
    builder.add_framework_edges([])
    return builder.graph()


def _edges(graph, edge_type: str) -> set[tuple[str, str]]:
    return {(s, t) for s, t, d in graph.edges(data=True) if d.get("edge_type") == edge_type}


def test_ts_svelte_v1_window_and_async_command_edges(tmp_path: Path) -> None:
    g = _build(
        _write(
            tmp_path,
            {
                "src-tauri/src/notes.rs": (
                    "#[tauri::command]\n"
                    "pub fn read_note(path: String) -> String { path }\n\n"
                    "#[tauri::command(async)]\n"
                    "pub async fn save_note(path: String) {}\n\n"
                    "pub fn not_a_command() {}\n"
                ),
                "src-tauri/src/gma.rs": (
                    "#[tauri::command(rename_all = \"snake_case\")]\n"
                    "pub fn extract_gma(path: String) {}\n"
                ),
                "ui/note.ts": (
                    'import { invoke } from "@tauri-apps/api/core";\n'
                    "export function openNote(path: string) {\n"
                    '  return invoke<string>("read_note", { path });\n'
                    "}\n"
                    "export function saveNote(path: string) {\n"
                    "  return invoke<Record<string, unknown>>('save_note', { path });\n"
                    "}\n"
                    "export function callPlain() {\n"
                    '  return invoke("not_a_command");\n'
                    "}\n"
                ),
                "app/ContextMenu.svelte": (
                    '<script lang="ts">\n'
                    'import { invoke } from "@tauri-apps/api/core";\n'
                    "function extract(path: string) {\n"
                    "  invoke('extract_gma', { path });\n"
                    "}\n"
                    "</script>\n"
                    "<!-- invoke('read_note') -->\n"
                    "<button on:click={() => extract('a')}>Go</button>\n"
                ),
                "ui/v1.ts": (
                    'import { invoke as callTauri } from "@tauri-apps/api/tauri";\n'
                    "export function legacy() {\n"
                    '  return callTauri("read_note");\n'
                    "}\n"
                ),
                "ui/global.js": (
                    "export function viaWindow() {\n"
                    '  window.__TAURI__.core.invoke("read_note");\n'
                    '  window.__TAURI__?.invoke("save_note");\n'
                    "}\n"
                ),
                "ui/ns.ts": (
                    'import * as core from "@tauri-apps/api/core";\n'
                    "export function viaNamespace() {\n"
                    '  return core.invoke("extract_gma");\n'
                    "}\n"
                ),
            },
        )
    )

    framework = _edges(g, "framework")
    assert ("ui/note.ts", "src-tauri/src/notes.rs") in framework
    assert g.edges["ui/note.ts", "src-tauri/src/notes.rs"]["imported_names"] == [
        "read_note",
        "save_note",
    ]
    assert ("app/ContextMenu.svelte", "src-tauri/src/gma.rs") in framework
    assert ("app/ContextMenu.svelte", "src-tauri/src/notes.rs") not in framework
    assert ("ui/v1.ts", "src-tauri/src/notes.rs") in framework
    assert ("ui/global.js", "src-tauri/src/notes.rs") in framework
    assert ("ui/ns.ts", "src-tauri/src/gma.rs") in framework

    binds = _edges(g, "framework_binds")
    assert ("ui/note.ts::openNote", "src-tauri/src/notes.rs::read_note") in binds
    assert ("ui/note.ts::saveNote", "src-tauri/src/notes.rs::save_note") in binds
    assert ("app/ContextMenu.svelte::extract", "src-tauri/src/gma.rs::extract_gma") in binds
    assert ("ui/v1.ts::legacy", "src-tauri/src/notes.rs::read_note") in binds
    assert ("ui/global.js::viaWindow", "src-tauri/src/notes.rs::read_note") in binds
    assert ("ui/global.js::viaWindow", "src-tauri/src/notes.rs::save_note") in binds
    assert ("ui/ns.ts::viaNamespace", "src-tauri/src/gma.rs::extract_gma") in binds
    assert ("ui/note.ts::callPlain", "src-tauri/src/notes.rs::not_a_command") not in binds


def test_duplicate_dynamic_and_unrelated_invoke_produce_no_edges(tmp_path: Path) -> None:
    g = _build(
        _write(
            tmp_path,
            {
                "src-tauri/src/a.rs": (
                    "#[tauri::command]\n"
                    "pub fn dup_cmd() {}\n\n"
                    "#[tauri::command]\n"
                    "pub fn unique_cmd() {}\n"
                ),
                "src-tauri/src/b.rs": (
                    "#[tauri::command]\n"
                    "pub fn dup_cmd() {}\n"
                ),
                "ui/dup_and_var.ts": (
                    'import { invoke } from "@tauri-apps/api/core";\n'
                    "declare const other: { invoke: (name: string) => void };\n"
                    "export function run(cmd: string) {\n"
                    '  invoke("dup_cmd");\n'
                    "  invoke(cmd);\n"
                    '  invoke("unique_" + "cmd");\n'
                    '  other.invoke("unique_cmd");\n'
                    '  const doc = \'invoke("unique_cmd")\';\n'
                    '  // invoke("unique_cmd")\n'
                    "  return doc;\n"
                    "}\n"
                ),
                "ui/unrelated.ts": (
                    'import { invoke } from "./local_rpc";\n'
                    "export function run() {\n"
                    '  return invoke("unique_cmd");\n'
                    "}\n"
                ),
                "ui/local_rpc.ts": "export function invoke(name: string) { return name; }\n",
                "ui/type_only.ts": (
                    'import type { invoke } from "@tauri-apps/api/core";\n'
                    "declare const other: { invoke: typeof invoke };\n"
                    'other.invoke("unique_cmd");\n'
                ),
            },
        )
    )

    framework = _edges(g, "framework")
    for src in ("ui/dup_and_var.ts", "ui/unrelated.ts", "ui/type_only.ts"):
        assert (src, "src-tauri/src/a.rs") not in framework
        assert (src, "src-tauri/src/b.rs") not in framework


def test_semicolon_type_arg_sfc_same_line_and_template_interpolation(tmp_path: Path) -> None:
    g = _build(
        _write(
            tmp_path,
            {
                "src-tauri/src/cmds.rs": (
                    "#[tauri::command]\n"
                    "pub fn save_item() {}\n\n"
                    "#[tauri::command]\n"
                    "pub fn greet() {}\n\n"
                    "#[tauri::command]\n"
                    "pub fn fetch_status() {}\n"
                ),
                "ui/typed.ts": (
                    'import { invoke } from "@tauri-apps/api/core";\n'
                    "export async function run() {\n"
                    '  await invoke<{ id: number; name: string }>("save_item", { id: 1 });\n'
                    '  const msg = `https://example.com ${await invoke("fetch_status", { ok: true })}`;\n'
                    '  const literal = `not a call: invoke("greet")`;\n'
                    "  return msg + literal;\n"
                    "}\n"
                ),
                "app/Banner.svelte": (
                    '<script lang="ts">\n'
                    'import { invoke } from "@tauri-apps/api/core";\n'
                    "</script>\n"
                    '<a href="https://docs.example">Don\'t miss</a> '
                    '<button on:click={() => invoke("greet")}>Hi</button>\n'
                ),
            },
        )
    )

    framework = _edges(g, "framework")
    assert ("ui/typed.ts", "src-tauri/src/cmds.rs") in framework
    assert g.edges["ui/typed.ts", "src-tauri/src/cmds.rs"]["imported_names"] == [
        "fetch_status",
        "save_item",
    ]
    assert ("app/Banner.svelte", "src-tauri/src/cmds.rs") in framework
    assert g.edges["app/Banner.svelte", "src-tauri/src/cmds.rs"]["imported_names"] == ["greet"]

    binds = _edges(g, "framework_binds")
    assert ("ui/typed.ts::run", "src-tauri/src/cmds.rs::save_item") in binds
    assert ("ui/typed.ts::run", "src-tauri/src/cmds.rs::fetch_status") in binds
    assert ("ui/typed.ts::run", "src-tauri/src/cmds.rs::greet") not in binds

