"""Regression tests for absolute ASP.NET action routes (issue #6614)."""

from __future__ import annotations

from repowise.core.workspace.extractors.base import ScanContext
from repowise.core.workspace.extractors.http.aspnet import AspNetDialect


def _extract(src: str):
    ctx = ScanContext("svc", "RController.cs", ".cs", src, {}, None)
    return list(AspNetDialect().extract(ctx))


def test_leading_slash_ignores_controller_prefix():
    src = (
        '[Route("api/r")]\n'
        "public class RController : ControllerBase\n"
        "{\n"
        '    [HttpGet("/health")]\n'
        "    public IActionResult Health() => Ok();\n"
        "}\n"
    )
    contracts = _extract(src)
    assert [c.contract_id for c in contracts] == ["http::GET::/health"]


def test_tilde_slash_ignores_controller_prefix():
    src = (
        '[Route("api/r")]\n'
        "public class RController : ControllerBase\n"
        "{\n"
        '    [HttpGet("~/health")]\n'
        "    public IActionResult Health() => Ok();\n"
        "}\n"
    )
    contracts = _extract(src)
    assert [c.contract_id for c in contracts] == ["http::GET::/health"]


def test_relative_path_still_joins_prefix():
    src = (
        '[Route("api/r")]\n'
        "public class RController : ControllerBase\n"
        "{\n"
        '    [HttpGet("health")]\n'
        "    public IActionResult Health() => Ok();\n"
        "}\n"
    )
    contracts = _extract(src)
    assert [c.contract_id for c in contracts] == ["http::GET::/api/r/health"]
