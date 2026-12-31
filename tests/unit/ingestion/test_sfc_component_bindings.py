from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.ingestion.test_star_import_barrel import _build_calls


def _app(ext: str, imports: str, tags: str) -> str:
    if ext == "vue":
        return f'<script setup lang="ts">\n{imports}\n</script>\n<template>{tags}</template>\n'
    return f'<script lang="ts">\n{imports}\n</script>\n{tags}\n'


@pytest.mark.parametrize("ext", ["svelte", "vue"])
def test_default_component_names_follow_each_binding(tmp_path: Path, ext: str):
    files = {
        f"App.{ext}": _app(
            ext,
            f'import Direct from "./Card.{ext}";\nimport {{ PrimaryButton as Save, Secondary }} from "./index";',
            "<Direct /><Save /><Secondary />",
        ),
        "index.ts": (
            f'export {{ default as PrimaryButton }} from "./Button.{ext}";\n'
            'export { Option as Secondary } from "./inner";\n'
        ),
        "inner.ts": f'export {{ default as Option }} from "./Cancel.{ext}";\n',
        f"Button.{ext}": _app(ext, "", "<button />"),
        f"Cancel.{ext}": _app(ext, "", "<button />"),
        f"Card.{ext}": _app(ext, "", "<div />"),
        f"other/Card.{ext}": _app(ext, "", "<div />"),
        f"Save.{ext}": _app(ext, "", "<div />"),
    }
    calls = _build_calls(tmp_path, files)
    assert {callee for caller, callee in calls if caller == f"App.{ext}::App"} == {
        f"{name}.{ext}::{name}" for name in ("Card", "Button", "Cancel")
    }


@pytest.mark.parametrize("ext", ["svelte", "vue"])
@pytest.mark.parametrize("original", ["missing", "helper", "Card"])
def test_named_export_never_falls_back_to_the_component(tmp_path: Path, ext: str, original: str):
    files = {
        f"App.{ext}": _app(ext, 'import { Card } from "./index";', "<Card />"),
        "index.ts": f'export {{ {original} as Card }} from "./Card.{ext}";\n',
        f"Card.{ext}": '<script module lang="ts">\nexport function helper() {}\n</script>\n',
    }
    calls = _build_calls(tmp_path, files)
    targets = {callee for caller, callee in calls if caller == f"App.{ext}::App"}
    assert targets == ({f"Card.{ext}::helper"} if original == "helper" else set())


@pytest.mark.parametrize("ext", ["svelte", "vue"])
def test_type_only_reexport_does_not_load_a_component(tmp_path: Path, ext: str):
    files = {
        f"App.{ext}": _app(ext, 'import { Card } from "./index";', "<Card />"),
        "index.ts": f'export type {{ default as Card }} from "./Card.{ext}";\n',
        f"Card.{ext}": _app(ext, "", "<div />"),
    }
    assert not _build_calls(tmp_path, files)


def test_named_helper_can_share_the_component_filename(tmp_path: Path):
    files = {
        "App.svelte": _app("svelte", 'import { Render } from "./index";', "<Render />"),
        "index.ts": 'export { Card as Render } from "./Card.svelte";\n',
        "Card.svelte": '<script module lang="ts">\nexport function Card() {}\n</script>\n',
    }
    assert _build_calls(tmp_path, files) == {("App.svelte::App", "Card.svelte::Card")}


@pytest.mark.parametrize("ext", ["svelte", "vue"])
def test_mixed_reexport_keeps_only_runtime_bindings(tmp_path: Path, ext: str):
    files = {
        f"App.{ext}": _app(ext, 'import { Shape, View } from "./index";', "<Shape /><View />"),
        "index.ts": f'export {{ type helper as Shape, default as View }} from "./Card.{ext}";\n',
        f"Card.{ext}": '<script module lang="ts">\nexport function helper() {}\n</script>\n',
    }
    assert _build_calls(tmp_path, files) == {(f"App.{ext}::App", f"Card.{ext}::Card")}


@pytest.mark.parametrize("ext", ["svelte", "vue"])
def test_type_only_name_in_a_mixed_import_is_not_a_value(tmp_path: Path, ext: str):
    files = {
        f"App.{ext}": _app(
            ext,
            f'import View, {{ type helper as Shape }} from "./Card.{ext}";',
            "<Shape /><View />",
        ),
        f"Card.{ext}": '<script module lang="ts">\nexport function helper() {}\n</script>\n',
    }
    assert _build_calls(tmp_path, files) == {(f"App.{ext}::App", f"Card.{ext}::Card")}


@pytest.mark.parametrize("ext", ["svelte", "vue"])
def test_direct_type_import_cannot_render_a_component(tmp_path: Path, ext: str):
    files = {
        f"App.{ext}": _app(ext, f'import type View from "./Card.{ext}";', "<View />"),
        f"Card.{ext}": _app(ext, "", "<div />"),
    }
    assert not _build_calls(tmp_path, files)
