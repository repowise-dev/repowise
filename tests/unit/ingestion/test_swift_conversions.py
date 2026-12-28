"""Swift arguments: what goes where, and what stays open."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.ingestion.test_swift_type_engine import _ask


@pytest.fixture
def one(tmp_path: Path):
    return lambda text: _ask(tmp_path, {"M.swift": text})


def test_a_call_that_no_function_of_ours_takes_stays_open_on_an_outside_type(one) -> None:
    assert one("""
struct Style {}
extension Label {
    func paint(_ s: Style) {}
    convenience init(style: Style) { self.init() }
}
extension UIView { func addSubview(_ s: Style) {} }
extension String { func hasPrefix(_ s: Style) -> Bool { true } ; func paint(_ s: Style) {} }
func run(l: Label, s: String, v: UIView, i: Int) {
    l.«misfit»paint(i); s.«text»paint(i); «made»Label(style: i)
    v.«apple»addSubview(i); s.«library»hasPrefix(i); l.«labels»paint(with: i)
}
""") == {
        "misfit": "?member", "text": "?member", "made": "?member",
        "apple": "outside", "library": "outside", "labels": "outside",
    }
