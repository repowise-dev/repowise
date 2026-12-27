"""Test items of a Rust file, found from its text."""

from __future__ import annotations

import pytest

from repowise.core.rust_test_code import rust_test_line_ranges


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("#[cfg(test)]\nmod tests {\n    fn helper() {}\n}\nfn live() {}\n", [(1, 4)]),
        # Any attribute of the item marks it, before or after the others.
        ('#[allow(x)]\n#[test]\n#[ignore = "slow"]\nfn a() {}\n', [(1, 4)]),
        ('#[cfg(all(test, feature = "x"))]\npub(crate) async fn a() {}\n', [(1, 2)]),
        ("#[cfg(test)]\nimpl Store {\n    fn seed(&self) {}\n}\n", [(1, 4)]),
        # The body is not the array type's brackets, nor ends at its semicolon.
        ("#[test]\nfn a(x: [u8; 2]) -> [u8; 3] {\n    x\n}\nfn live() {}\n", [(1, 4)]),
        ("#[cfg(test)]\nmod tests;\nfn live() {}\n", [(1, 2)]),
        # What opens a string or a block inside another is text.
        (
            '#[test]\nfn a() {\n    p(r"C:\\", r#"{"}"#, \'{\', "}\\"}");\n}\nfn live() {}\n',
            [(1, 4)],
        ),
        ("// #[cfg(test)]\nmod live {}\n", []),
        ("#[cfg(not(test))]\nmod live {}\n", []),
        ("#[cfg(not(any(test, unix)))]\nmod live {}\n", []),
        ('#[cfg(any(test, feature = "mock"))]\nmod live {}\n', []),
        ('#[cfg(any(test, feature = "test-util"))]\nmod support {}\n', [(1, 2)]),
        ('#[cfg(any(test, feature = "testnet"))]\nmod live {}\n', []),
        ("#[cfg(any(all(test, unix), test))]\nmod t {}\n", [(1, 2)]),
        ("/* /* */ #[cfg(test)] mod a { */\nfn live() {}\n", []),
        ("m! { #[test] fn a(1) -> 2 }\nfn live() {}\n", [(1, 1)]),
        ('#[cfg(feature = "test")]\nmod live {}\n', []),
        # What the gate leaves out of a build besides functions and modules.
        ("#[cfg(test)]\nuse x::y;\nfn live() {}\n", [(1, 2)]),
        ('#[cfg(test)]\nconst A: [u8; 2] = [1, 2];\nconst LIVE: u8 = 1;\n', [(1, 2)]),
        (
            "Pattern {\n    #[cfg(test)]\n    tests: &[Test {\n        a: 1,\n    }],\n    live: 2,\n}\n",
            [(2, 5)],
        ),
        ("P {\n    #[cfg(test)]\n    seed: 1 }\nfn live() {}\n", [(2, 3)]),
        ("#[cfg(test)]\nstruct A {\n    x: u8,\n}\nfn live() {}\n", [(1, 4)]),
        (
            "#[cfg(test)]\nconst A: Map<u8, u8> =\n    Map::from([\n    (1, 2),\n]);\nfn live() {}\n",
            [(1, 5)],
        ),
        (
            "#[cfg(test)]\nlet a = if b {\n    1\n} else {\n    2\n};\nlive();\n",
            [(1, 6)],
        ),
        ("P {\n    #[cfg(test)]\n    cut: 1", [(2, 3)]),
        ("#[cfg(not(test))]\nconst LIVE: u8 = 1;\n", []),
        ("#[latest]\nconst LIVE: u8 = 1;\n", []),
        ("#[cfg(test)]\nmod cut {\n    fn a(", [(1, 3)]),
    ],
)
def test_rust_test_line_ranges(source: str, expected: list[tuple[int, int]]) -> None:
    assert rust_test_line_ranges(source) == expected
