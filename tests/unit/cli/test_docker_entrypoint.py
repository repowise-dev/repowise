"""The Docker entrypoint keeps a keyless server's UI inside the container and
starts the API with proxy headers off, as ``repowise serve`` does."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

_ENTRYPOINT = Path(__file__).resolve().parents[3] / "docker" / "entrypoint.sh"
_WEB_DIR = "/app/web/packages/web"


def _run(tmp_path: Path, env: dict[str, str]) -> tuple[str, str, str]:
    """Run the entrypoint with ``uvicorn`` and ``node`` stubbed; returns
    (uvicorn args, node HOSTNAME, stdout)."""
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is not available")
    bin_dir = tmp_path / "bin"
    web = tmp_path / "web"
    bin_dir.mkdir()
    web.mkdir()
    out = tmp_path.as_posix()
    (bin_dir / "uvicorn").write_text(f'#!/bin/bash\necho "$@" > "{out}/uvicorn.args"\n')
    (bin_dir / "node").write_text(f'#!/bin/bash\necho "$HOSTNAME" > "{out}/node.host"\n')
    for stub in bin_dir.iterdir():
        stub.chmod(0o755)
    script = tmp_path / "entrypoint.sh"
    script.write_text(_ENTRYPOINT.read_text(encoding="utf-8").replace(_WEB_DIR, web.as_posix()))
    base = {k: v for k, v in os.environ.items() if k != "REPOWISE_API_KEY"}
    run_env = {
        **base,
        **env,
        "PATH": f"{bin_dir.as_posix()}{os.pathsep}{base.get('PATH', '')}",
        "PORT_BACKEND": "7337",
        "PORT_FRONTEND": "3000",
    }
    result = subprocess.run(
        [bash, script.as_posix()], env=run_env, capture_output=True, text=True, timeout=60
    )
    # `wait -n` returns when the first stub exits; let the other finish writing.
    for name in ("uvicorn.args", "node.host"):
        for _ in range(50):
            if (tmp_path / name).exists():
                break
            subprocess.run([bash, "-c", "sleep 0.1"], check=False)
    return (
        (tmp_path / "uvicorn.args").read_text().strip(),
        (tmp_path / "node.host").read_text().strip(),
        result.stdout,
    )


def test_keyless_container_keeps_the_ui_inside(tmp_path: Path) -> None:
    args, ui_host, out = _run(tmp_path, {})
    assert "--no-proxy-headers" in args
    assert ui_host == "127.0.0.1"
    assert "REPOWISE_API_KEY is not set" in out


def test_keyed_container_publishes_the_ui(tmp_path: Path) -> None:
    args, ui_host, out = _run(tmp_path, {"REPOWISE_API_KEY": "k"})
    assert "--no-proxy-headers" in args
    assert ui_host == "0.0.0.0"
    assert "WARNING" not in out


def test_an_empty_key_counts_as_set_as_on_the_server(tmp_path: Path) -> None:
    """The server reads ``REPOWISE_API_KEY=""`` as configured (deps._API_KEY)."""
    _args, ui_host, _out = _run(tmp_path, {"REPOWISE_API_KEY": ""})
    assert ui_host == "0.0.0.0"
