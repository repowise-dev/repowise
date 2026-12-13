"""Kotlin byte-preserving source prep: the trailing comma of a catch parameter."""

from __future__ import annotations

import pytest

from repowise.core.ingestion.sfc_source import prepare_source


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (b"try { a() } catch (e: E,) { b() }", b"try { a() } catch (e: E ) { b() }"),
        (
            b'} catch (\n    @Suppress("X", "Y") t: Throwable, // why\n) {',
            b'} catch (\n    @Suppress("X", "Y") t: Throwable  // why\n) {',
        ),
        (b"} catch (\r\n    e: E,\r\n) {", b"} catch (\r\n    e: E \r\n) {"),
        (b'catch (@Suppress(")") e: E,) {}', b'catch (@Suppress(")") e: E ) {}'),
        (b"catch (e: E, /* why */) {}", b"catch (e: E  /* why */) {}"),
    ],
)
def test_only_the_trailing_comma_is_blanked(source: bytes, expected: bytes) -> None:
    assert prepare_source("kotlin", source) == expected


@pytest.mark.parametrize(
    "source",
    [
        b"try { a() } catch (e: E) { b() }",
        b'catch (@Suppress("A", "B") e: E) {}',
        b"fun f(a: Int, b: Int,) = listOf(a, b,)",
        b"val catchAll = f(x,)",
        b'val s = "catch (x,)"',
        b"// catch (a,)",
        b"/* catch (a,) */",
        b'val r = """catch (e: E,)"""',
        b"val c = '\"'; val s = \"catch (x,)\"",
        b"} catch (e: E // a note,\n) {",
        b"catch (e: E /* a note, */) {}",
        b"",
    ],
)
def test_other_trailing_commas_and_catches_without_one_are_untouched(source: bytes) -> None:
    assert prepare_source("kotlin", source) == source
