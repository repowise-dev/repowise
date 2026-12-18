"""Unit tests for ArkTS AST parsing (symbols, imports, calls, heritage)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import ASTParser


def _parse_arkts(tmp_path: Path, rel_path: str, content: str):
    file_path = tmp_path / rel_path
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content, encoding="utf-8")
    info = FileInfo(
        path=rel_path,
        abs_path=str(file_path),
        language="arkts",
        size_bytes=file_path.stat().st_size,
        git_hash="",
        last_modified=datetime.now(UTC),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )
    return ASTParser().parse_file(info, content.encode("utf-8"))


class TestArkTsExtractor:
    def test_extracts_struct_component_methods_imports_and_calls(self, tmp_path: Path) -> None:
        source = """\
import { UIAbility } from '@kit.AbilityKit';
import { ChildCard } from './ChildCard';
import { formatLabel } from '../common/Format';
import nativeEngine, { RawFrame } from 'libspektralab.so';

export interface RenderOptions {
  fastMode: boolean;
}

export function buildOptions(fast: boolean): RenderOptions {
  return { fastMode: fast };
}

@Entry
@Component
export struct GalleryPage {
  @State private selected: number = 0;

  private handleSelect(idx: number): void {
    this.selected = idx;
    const opts = buildOptions(true);
    nativeEngine.beginOperation();
    formatLabel(String(opts.fastMode));
  }

  build() {
    Column({ space: 8 }) {
      ChildCard({ index: this.selected })
      Button('Go') {
        Text(formatLabel('ok'))
      }.onClick(() => this.handleSelect(1))
    }.width('100%')
  }
}

export class AppAbility extends UIAbility {
  onCreate(): void {}
}
"""
        parsed = _parse_arkts(tmp_path, "entry/src/main/ets/pages/GalleryPage.ets", source)

        symbols_by_name = {s.name: s for s in parsed.symbols}
        assert "GalleryPage" in symbols_by_name
        assert symbols_by_name["GalleryPage"].kind == "class"
        assert {"@Entry", "@Component"} <= set(symbols_by_name["GalleryPage"].decorators)
        assert "RenderOptions" in symbols_by_name
        assert symbols_by_name["RenderOptions"].kind == "interface"
        assert "buildOptions" in symbols_by_name
        assert "handleSelect" in symbols_by_name
        assert symbols_by_name["handleSelect"].parent_name == "GalleryPage"
        assert symbols_by_name["handleSelect"].visibility == "private"
        assert "build" in symbols_by_name
        assert symbols_by_name["build"].parent_name == "GalleryPage"
        assert "AppAbility" in symbols_by_name

        import_modules = {imp.module_path for imp in parsed.imports}
        assert import_modules == {
            "@kit.AbilityKit",
            "./ChildCard",
            "../common/Format",
            "libspektralab.so",
        }

        call_targets = {c.target_name for c in parsed.calls}
        assert {"ChildCard", "buildOptions", "formatLabel", "handleSelect", "beginOperation"} <= call_targets
        # ArkUI builtins are filtered out of the call graph.
        assert "Column" not in call_targets
        assert "Text" not in call_targets
        assert "width" not in call_targets

    def test_extracts_ambient_typed_export_const_from_dts(self, tmp_path: Path) -> None:
        source = """\
export interface RawFrame { pixels: ArrayBuffer; width: number; height: number; }
export const decodeRaw: (fd: number, cacheDir: string) => RawFrame;
export const beginOperation: () => number;
export const renderLinear: typeof decodeRaw;
"""
        file_path = tmp_path / "entry/src/main/cpp/types/libdemo/index.d.ts"
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(source, encoding="utf-8")
        info = FileInfo(
            path="entry/src/main/cpp/types/libdemo/index.d.ts",
            abs_path=str(file_path),
            language="typescript",
            size_bytes=file_path.stat().st_size,
            git_hash="",
            last_modified=datetime.now(UTC),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        parsed = ASTParser().parse_file(info, source.encode("utf-8"))
        by_name = {s.name: s for s in parsed.symbols}
        assert by_name["RawFrame"].kind == "interface"
        assert by_name["decodeRaw"].kind == "function"
        assert by_name["beginOperation"].kind == "function"
        assert "renderLinear" in by_name
