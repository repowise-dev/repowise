"""C source sanitizer: export macros ahead of a definition's type and restrict macros."""

from __future__ import annotations

import pytest

from repowise.core.ingestion.lang_helpers.source_prep import prepare_c_source, prepare_cpp_source
from repowise.core.ingestion.parser import ASTParser
from tests.unit.ingestion.parser._helpers import _make_file_info

AFTER = b"\nint after(void)\n{\n  return 0;\n}\n"


def _functions(source: bytes, path: str = "src/a.c", language: str = "c") -> list[tuple[str, int, int]]:
    parsed = ASTParser().parse_file(_make_file_info(path, language), source)
    return [(s.name, s.start_line, s.end_line) for s in parsed.symbols if s.kind == "function"]


@pytest.mark.parametrize(
    ("head", "name"),
    [
        (b"MagickExport MagickBooleanType GetImageStatistics(const Image *image,\n  ExceptionInfo *e)", "GetImageStatistics"),
        (b"PNG_EXPORT png_uint_32 png_get_x(png_structp p)", "png_get_x"),
        (b"ZEXTERN uLong ZEXPORT crc32(uLong crc, const Bytef *buf)", "crc32"),  # parses as it is
        (b"MagickExport MagickBooleanType\nGetY(Image *image)", "GetY"),
        (b"static MagickExport struct node *make_node(int v)", "make_node"),
        (b"void b2Scatter(b2BodyState* B2_RESTRICT states, int n)", "b2Scatter"),
        # An all-capital return type is a type, not a calling convention.
        (b"EXPORT_API UINT Foo(void)", "Foo"),
        (b"DLL_EXPORT BOOL WINAPI Bar(int x)", "Bar"),
        # A double-underscore type is a type too.
        (b"static __always_inline __u32 hash32(__u32 v)", "hash32"),
        (b"MagickExport double GetPseudoRandomValue(\n  RandomInfo *magick_restrict random_info)", "GetPseudoRandomValue"),
        (b"MagickExport MagickBooleanType SetMethod(\n  CacheView *magick_restrict view,\n  const int m)", "SetMethod"),
    ],
)
def test_a_definition_behind_an_export_or_restrict_macro_is_indexed(head: bytes, name: str) -> None:
    source = head + b"\n{\n  return 0;\n}\n" + AFTER
    found = _functions(source)
    assert [f[0] for f in found] == [name, "after"]
    assert found[0][1] == 1
    assert len(prepare_c_source(source)) == len(source)
    assert prepare_c_source(source).count(b"\n") == source.count(b"\n")


@pytest.mark.parametrize(
    "source",
    [
        # One type name: nothing to blank.
        b"MagickBooleanType Get(Image *image)\n{\n  return 1;\n}\n",
        b"static const struct node *find(struct tree *t)\n{\n  return 0;\n}\n",
        b"unsigned long long hash(const char *s)\n{\n  return 0;\n}\n",
        # A prototype, not a definition.
        b"MagickExport MagickBooleanType Get(Image *image);\n",
        # A typedef, a directive, a comment and a #define body.
        b"typedef MagickExport MagickBooleanType (*Fn)(Image *image);\n",
        b"#define DECL MagickExport MagickBooleanType Get(Image *image) {\n",
        b"/*\nMagickExport MagickBooleanType Get(Image *image)\n{\n*/\n",
        # Indented: inside a body, never a definition head.
        b"int f(void)\n{\n  foo bar(x) { }\n}\n",
        # A restrict macro not after a pointer's star, or in a string or a comment.
        b"void f(int B2_RESTRICT)\n{\n}\n",
        b'const char *s = "* B2_RESTRICT v";\n',
        b"int x; // a * B2_RESTRICT b\n",
        # A type then a calling convention: the grammar reads it, and the type stays.
        b"png_voidp PNGAPI png_malloc(png_structrp p)\n{\n  return 0;\n}\n",
        b"HRESULT __stdcall Foo(int x)\n{\n  return 0;\n}\n",
        b"ZEXTERN uLong ZEXPORT crc32(uLong crc, const Bytef *buf)\n{\n  return 0;\n}\n",
    ],
)
def test_other_heads_are_left_as_they_are(source: bytes) -> None:
    assert prepare_c_source(source) == source


def test_only_the_macro_ahead_of_the_type_is_blanked() -> None:
    source = b"MagickExport MagickBooleanType Get(Image *image)\n{\n  return 1;\n}\n"
    assert prepare_c_source(source) == b"             MagickBooleanType Get(Image *image)\n{\n  return 1;\n}\n"


def test_a_cpp_restrict_macro_parameter_is_blanked() -> None:
    source = b"B2_FORCE_INLINE void b2Scatter(b2BodyState* B2_RESTRICT states)\n{\n  int x = 1;\n}\n"
    assert b"B2_RESTRICT" not in prepare_cpp_source(source)
    assert _functions(source, "src/solver.inl", "cpp")[0][0] == "b2Scatter"
