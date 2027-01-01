"""``repowise offline bundle``: what it stages, the manifest, the variables it prints."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import subprocess
import tarfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.commands import offline_cmd
from repowise.cli.main import cli
from repowise.core.ingestion.parser import grammars

from ._real_call_guard import guard_real_calls


def _web_tarball() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("server.js")
        info.size = 2
        tar.addfile(info, io.BytesIO(b"//"))
    return buf.getvalue()


WEB_BYTES = _web_tarball()


@pytest.fixture(autouse=True)
def _offline_sources(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """No network: grammars and fastembed stubbed, the web UI from a local tarball."""
    guard_real_calls(monkeypatch)
    monkeypatch.setattr(grammars, "fetch_runtime_grammars", lambda cache_dir: [])
    real_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a: (
            None
            if name == "fastembed"
            # uv-made test environments have no pip: say it is there unless a test says not.
            else importlib.util.spec_from_loader("pip", loader=None)
            if name == "pip"
            else real_find_spec(name, *a)
        ),
    )
    staged = tmp_path / "staged"
    staged.mkdir()
    (staged / "repowise-web.tar.gz").write_bytes(WEB_BYTES)
    monkeypatch.setenv("REPOWISE_WEB_BUNDLE", str(staged))
    return staged


def _run(*args: str):
    return CliRunner().invoke(cli, ["offline", "bundle", *args], catch_exceptions=False)


def test_bundle_stages_web_ui_skips_the_rest_and_writes_a_manifest(tmp_path: Path) -> None:
    out = tmp_path / "bundle"
    result = _run(str(out))

    assert result.exit_code == 0, result.output
    assert "SKIP grammars: every grammar ships in a wheel" in result.output
    assert "SKIP embedding model: local-embed extra not installed" in result.output
    tarball = out / "web" / "repowise-web.tar.gz"
    assert tarball.read_bytes() == WEB_BYTES
    digest = hashlib.sha256(WEB_BYTES).hexdigest()
    from repowise.cli import __version__

    version_digest = hashlib.sha256(__version__.encode()).hexdigest()
    assert (out / "MANIFEST").read_bytes() == (
        f"{version_digest}  web/VERSION\n{digest}  web/repowise-web.tar.gz\n".encode()
    )
    assert "REPOWISE_OFFLINE=1" in result.output
    assert f"REPOWISE_WEB_BUNDLE={out / 'web'}" in result.output
    assert "REPOWISE_GRAMMAR_DIR" not in result.output


def test_bundle_refuses_before_staging_when_offline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("REPOWISE_OFFLINE", "1")
    out = tmp_path / "bundle"
    result = _run(str(out))

    assert result.exit_code == 1
    assert "REPOWISE_OFFLINE is set" in result.output
    assert not out.exists()


def test_bundle_stages_runtime_grammars_and_names_their_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fetch(cache_dir: str):
        Path(cache_dir).mkdir(parents=True)
        (Path(cache_dir) / "cobol.so").write_bytes(b"x")
        return [("cobol", True, "")]

    monkeypatch.setattr(grammars, "fetch_runtime_grammars", fetch)
    out = tmp_path / "bundle"
    result = _run(str(out))

    assert result.exit_code == 0, result.output
    assert f"REPOWISE_GRAMMAR_DIR={out / 'grammars'}" in result.output
    assert "grammars/cobol.so" in (out / "MANIFEST").read_text()


def test_bundle_fails_when_a_part_fails_but_still_stages_the_others(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        grammars, "fetch_runtime_grammars", lambda cache_dir: [("apex", False, "Download error")]
    )
    result = _run(str(tmp_path / "bundle"), "--embed-model", "BAAI/bge-small-en-v1.5")

    assert result.exit_code == 1
    assert "FAIL grammars: apex (Download error)" in result.output
    assert "FAIL embedding model: needs fastembed" in result.output
    assert (tmp_path / "bundle" / "web" / "repowise-web.tar.gz").exists()


def test_bundle_reports_a_missing_web_tarball(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("REPOWISE_WEB_BUNDLE", str(tmp_path / "missing.tar.gz"))
    result = _run(str(tmp_path / "bundle"))

    assert result.exit_code == 1
    assert "FAIL web UI" in result.output
    assert not (tmp_path / "bundle" / "web" / "repowise-web.tar.gz").exists()


def test_wheels_runs_pip_download_for_this_version_and_platform(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from repowise.cli import __version__

    calls: list[list[str]] = []

    def fake_run(cmd, **_kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(offline_cmd.subprocess, "run", fake_run)
    result = _run(
        str(tmp_path / "bundle"),
        "--wheels",
        "--extras",
        "local-embed",
        "--platform",
        "manylinux2014_x86_64",
        "--python-version",
        "3.12",
    )

    assert result.exit_code == 0, result.output
    (cmd,) = calls
    assert cmd[1:6] == ["-P", "-m", "pip", "download", f"repowise[local-embed]=={__version__}"]
    assert "--only-binary=:all:" in cmd
    assert cmd[-4:] == ["--platform", "manylinux2014_x86_64", "--python-version", "3.12"]
    assert "repowise[local-embed]" in result.output


def test_wheels_without_pip_fails_with_the_command_that_adds_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    real_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a: None if name == "pip" else real_find_spec(name, *a),
    )
    monkeypatch.setattr(
        offline_cmd.subprocess, "run", lambda *a, **k: pytest.fail("pip must not run without pip")
    )
    result = _run(str(tmp_path / "bundle"), "--wheels")

    assert result.exit_code != 0
    assert "FAIL wheels" in result.output
    assert "pip is not installed" in result.output
    assert "OK   web UI" in result.output


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_a_glibc_platform_also_takes_wheels_for_older_glibc(arch: str) -> None:
    """tree-sitter-language-pack ships only 2_34 wheels, most others 2014."""
    tags = offline_cmd._pip_platforms(f"manylinux_2_34_{arch}")

    assert tags[0] == f"manylinux_2_34_{arch}"
    assert {f"manylinux_2_28_{arch}", f"manylinux_2_17_{arch}", f"manylinux2014_{arch}"} <= set(
        tags
    )
    assert f"manylinux_2_35_{arch}" not in tags


def test_a_glibc_older_than_2014_never_takes_2014_wheels() -> None:
    assert "manylinux2014_x86_64" not in offline_cmd._pip_platforms("manylinux_2_12_x86_64")
    assert "manylinux_2_5_x86_64" in offline_cmd._pip_platforms("manylinux_2_12_x86_64")
    assert "manylinux_2_16_aarch64" not in offline_cmd._pip_platforms("manylinux_2_34_aarch64")


def test_other_platforms_are_passed_as_given() -> None:
    assert offline_cmd._pip_platforms("") == []
    assert offline_cmd._pip_platforms("win_amd64") == ["win_amd64"]
    assert offline_cmd._pip_platforms(None) == []


def test_rebundling_from_the_bundle_itself_keeps_the_tarball(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out = tmp_path / "bundle"
    assert _run(str(out)).exit_code == 0
    monkeypatch.setenv("REPOWISE_WEB_BUNDLE", str(out / "web"))

    result = _run(str(out))

    assert result.exit_code == 0, result.output
    assert (out / "web" / "repowise-web.tar.gz").read_bytes() == WEB_BYTES
    assert not (out / "web" / "repowise-web.tar.gz.part").exists()


def test_printed_variables_keep_brackets_in_paths(tmp_path: Path) -> None:
    out = tmp_path / "[x]" / "bundle"
    result = _run(str(out))

    assert result.exit_code == 0, result.output
    assert f"REPOWISE_WEB_BUNDLE={out / 'web'}" in result.output


def test_a_mirror_error_page_is_not_staged_as_the_web_ui(
    _offline_sources: Path, tmp_path: Path
) -> None:
    (_offline_sources / "repowise-web.tar.gz").write_bytes(b"<html>Not found</html>")
    result = _run(str(tmp_path / "bundle"))

    assert result.exit_code == 1
    assert "not a web UI tarball" in result.output
    assert not list((tmp_path / "bundle" / "web").iterdir())


def test_a_missing_tarball_reports_the_real_cause(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("REPOWISE_WEB_BUNDLE", str(tmp_path / "gone" / "repowise-web.tar.gz"))
    result = _run(str(tmp_path / "bundle"))

    assert result.exit_code == 1
    assert "not a web UI tarball" not in result.output


def test_rebundling_from_a_bundle_for_another_version_fails_and_keeps_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out = tmp_path / "bundle"
    assert _run(str(out)).exit_code == 0
    (out / "web" / "VERSION").write_text("0.0.1")
    monkeypatch.setenv("REPOWISE_WEB_BUNDLE", str(out / "web"))

    result = _run(str(out))

    assert result.exit_code == 1
    assert "is the web UI for 0.0.1" in result.output
    assert (out / "web" / "repowise-web.tar.gz").read_bytes() == WEB_BYTES
