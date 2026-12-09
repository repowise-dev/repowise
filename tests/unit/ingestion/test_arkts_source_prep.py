"""Unit tests for the byte-preserving ArkTS source sanitizer."""

from __future__ import annotations

import time

import pytest
import tree_sitter_typescript as tsts
from tree_sitter import Language, Parser

from repowise.core.ingestion.lang_helpers.arkts_source import prepare_arkts_source

_TS_PARSER = Parser(Language(tsts.language_typescript()))


def _assert_clean_and_offset_preserved(source: str) -> bytes:
    raw = source.encode("utf-8")
    prepared = prepare_arkts_source(raw)
    assert len(prepared) == len(raw)
    assert prepared.count(b"\n") == raw.count(b"\n")
    tree = _TS_PARSER.parse(prepared)
    assert not tree.root_node.has_error, prepared.decode("utf-8", errors="replace")
    return prepared


class TestArkTsSourcePrep:
    def test_component_struct_and_ui_tree(self) -> None:
        source = """\
import { image } from '@kit.ImageKit';
import { helper } from '../common/Helper';

@Entry
@Component
export struct PhotoCard {
  @Prop @Watch('onTitleChange') title: string = '';
  @Link active: boolean;
  @StorageProp('topInset') private topInset: number = 0;
  @State private count: number = 0;

  private onTitleChange(): void {
    helper(this.title);
  }

  @Builder
  badge(label: string) {
    Row({ space: 4 }) {
      Text(label).fontSize(12)
    }.padding({ left: 6, right: 6 })
  }

  build() {
    Column({ space: 8 }) {
      if (this.active) {
        this.badge(this.title)
      } else {
        Column() {}
          .width(4)
          .height(4)
      }
      ForEach([1, 2], (n: number) => {
        ListItem() {
          Text(String(n))
        }.id('item-' + n)
      }, (n: number) => String(n))
    }.width('100%').onClick(() => this.onTitleChange())
  }
}
"""
        prepared = _assert_clean_and_offset_preserved(source)
        assert b"export class  PhotoCard" in prepared
        assert b"this.onTitleChange()" in prepared

    def test_top_level_decorated_functions_and_styles(self) -> None:
        source = """\
@Builder
export function sharedBadge(name: string) {
  Row() {
    Text(name)
  }.width('100%')
}

@Extend(Text)
function fancyText(size: number) {
  .fontSize(size)
  .fontColor('#FFFFFF')
}

@Styles
function cardStyle() {
  .width('100%')
  .padding(8)
}

@Concurrent
export async function decodeChunk(buf: ArrayBuffer): Promise<number> {
  return buf.byteLength;
}
"""
        prepared = _assert_clean_and_offset_preserved(source)
        assert b"export function sharedBadge" in prepared
        assert b"function fancyText" in prepared
        assert b"export async function decodeChunk" in prepared

    def test_non_declaration_struct_identifiers_untouched(self) -> None:
        source = """\
const struct = 42;
interface Config {
  struct: string;
}
function read(cfg: Config): string {
  // struct Fake { }
  const msg = "struct Fake { }";
  return cfg.struct + msg + String(struct);
}
"""
        prepared = _assert_clean_and_offset_preserved(source)
        assert prepared == source.encode("utf-8")

    @pytest.mark.parametrize(
        "source",
        [
            "struct Tight{\n  build(){\n    Column(){\n      Text('a')\n    }.width('100%')\n  }\n}\n",
            "@ComponentV2\nexport default struct V2View {\n  @Local count: number = 0;\n  build() {\n    switch (this.count) {\n      case 1: {\n        Column() { Text('one') }.width('100%')\n        break;\n      }\n      default:\n        break;\n    }\n  }\n}\n",
            "@CustomDialog\nstruct ConfirmBox {\n  controller?: CustomDialogController;\n  build() {\n    Wrapper<string>() {\n      Text('ok')\n    }.padding(12)\n  }\n}\n",
        ],
        ids=["no-space-braces", "component-v2-switch-case", "custom-dialog-generic"],
    )
    def test_edge_cases_parse_cleanly(self, source: str) -> None:
        _assert_clean_and_offset_preserved(source)

    def test_many_bare_struct_words_stay_linear(self) -> None:
        # Each ``struct`` scans ahead for its body brace. Unbounded, this input
        # took close to two minutes; the header token budget keeps it linear.
        source = b"struct a " * 20000
        start = time.perf_counter()
        prepared = prepare_arkts_source(source)
        assert time.perf_counter() - start < 10
        assert prepared == source
