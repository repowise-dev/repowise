"""repowise.core.extras: install-method detection, the install plan, and the missing-extra error."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from repowise.core import extras
from repowise.core.extras import (
    CONDA,
    EDITABLE,
    PIPX,
    SYSTEM,
    UV_TOOL,
    VENV,
    ExtraInstallError,
    InstallPlan,
    MissingExtraError,
    detect_install_method,
    plan_install,
    plan_packages,
    plan_plugin,
)

PY = "/envs/repowise/bin/python"


def _env(tmp_path: Path, marker: str | None = None, *, folder: bool = False) -> Path:
    root = tmp_path / "env"
    root.mkdir()
    if marker:
        (root / marker).mkdir() if folder else (root / marker).write_text("")
    return root


# --- detection -------------------------------------------------------------


def test_a_uv_tool_environment_is_known_by_its_receipt(tmp_path: Path) -> None:
    root = _env(tmp_path, "uv-receipt.toml")
    assert detect_install_method(prefix=root, base_prefix="/usr", editable=False) == UV_TOOL


def test_a_pipx_environment_is_known_by_its_metadata(tmp_path: Path) -> None:
    root = _env(tmp_path, "pipx_metadata.json")
    assert detect_install_method(prefix=root, base_prefix="/usr", editable=False) == PIPX


def test_a_path_named_pipx_is_not_proof_of_pipx(tmp_path: Path) -> None:
    root = tmp_path / "pipx" / "venvs" / "repowise"
    root.mkdir(parents=True)
    assert detect_install_method(prefix=root, base_prefix="/usr", editable=False) == VENV


def test_a_conda_environment_is_known_by_conda_meta(tmp_path: Path) -> None:
    root = _env(tmp_path, "conda-meta", folder=True)
    assert detect_install_method(prefix=root, base_prefix=root, editable=False) == CONDA


def test_a_plain_virtualenv_differs_from_its_base(tmp_path: Path) -> None:
    root = _env(tmp_path)
    assert detect_install_method(prefix=root, base_prefix=tmp_path, editable=False) == VENV


def test_the_base_interpreter_itself_is_system(tmp_path: Path) -> None:
    root = _env(tmp_path)
    assert detect_install_method(prefix=root, base_prefix=root, editable=False) == SYSTEM


def test_a_source_checkout_wins_over_the_environment_it_sits_in(tmp_path: Path) -> None:
    root = _env(tmp_path, "uv-receipt.toml")
    assert detect_install_method(prefix=root, base_prefix="/usr", editable=True) == EDITABLE


# --- the plan --------------------------------------------------------------


def _which(*present: str):
    return lambda name: f"/bin/{name}" if name in present else None


def _plan(method: str, **kwargs: Any) -> InstallPlan:
    kwargs.setdefault("which", _which())
    kwargs.setdefault("has_pip", True)
    kwargs.setdefault("writable", True)
    kwargs.setdefault("externally_managed", False)
    return plan_install("litellm", method=method, python=PY, **kwargs)


def test_uv_tool_adds_the_package_with_uv_pip_against_its_own_interpreter() -> None:
    plan = _plan(UV_TOOL, which=_which("uv"))
    assert plan.runnable
    assert plan.argv[:5] == ("uv", "pip", "install", "--python", PY)
    assert plan.argv[5].startswith("litellm")


def test_uv_tool_without_uv_on_path_prints_the_command() -> None:
    plan = _plan(UV_TOOL)
    assert not plan.runnable
    assert "uv is not on PATH" in plan.reason


def test_a_package_of_its_own_installs_the_way_an_extra_does() -> None:
    plan = plan_packages(
        "repowise-sentry", ("repowise-sentry",), method=UV_TOOL, python=PY, which=_which("uv")
    )
    assert plan.runnable and plan.extra == "repowise-sentry"
    assert plan.argv == ("uv", "pip", "install", "--python", PY, "repowise-sentry")


def test_pipx_uses_the_venvs_own_pip_so_the_target_is_this_interpreter() -> None:
    plan = _plan(PIPX, which=_which("pipx"))
    assert plan.runnable
    assert plan.argv[:5] == (PY, "-P", "-m", "pip", "install")


def test_pipx_without_pip_injects_into_the_venv_by_its_name() -> None:
    plan = _plan(PIPX, has_pip=False, which=_which("pipx"))
    assert plan.runnable
    assert plan.argv[:3] == ("pipx", "inject", "repowise")


def test_pipx_with_neither_pip_nor_pipx_prints_the_command() -> None:
    plan = _plan(PIPX, has_pip=False)
    assert not plan.runnable
    assert "pipx is not on PATH" in plan.reason


@pytest.mark.parametrize("method", [CONDA, VENV, SYSTEM])
def test_pip_environments_use_this_interpreters_pip(method: str) -> None:
    plan = _plan(method)
    assert plan.runnable
    assert plan.argv[:5] == (PY, "-P", "-m", "pip", "install")


def test_a_venv_without_pip_uses_uv_when_there_is_one() -> None:
    plan = _plan(VENV, has_pip=False, which=_which("uv"))
    assert plan.runnable
    assert plan.argv[:2] == ("uv", "pip")


def test_a_venv_with_neither_pip_nor_uv_prints_the_command() -> None:
    plan = _plan(VENV, has_pip=False)
    assert not plan.runnable


def test_a_source_checkout_is_never_installed_into() -> None:
    plan = _plan(EDITABLE, which=_which("uv", "pipx"))
    assert not plan.runnable
    assert "source checkout" in plan.reason


def test_a_system_managed_python_is_never_installed_into() -> None:
    plan = _plan(SYSTEM, externally_managed=True)
    assert not plan.runnable
    assert "managed by the system" in plan.reason


def test_an_environment_this_user_cannot_write_is_never_installed_into() -> None:
    plan = _plan(VENV, writable=False)
    assert not plan.runnable
    assert "cannot write" in plan.reason


def test_the_pins_come_from_the_extra() -> None:
    (req,) = extras.requirements("litellm")
    assert req.startswith("litellm") and "<2" in req


def test_the_printed_command_quotes_what_a_shell_would_redirect() -> None:
    command = _plan(VENV).command
    assert '"litellm' in command and command.endswith('"')
    assert command.startswith(f"{PY} -P -m pip install ")


def test_an_unknown_extra_is_refused() -> None:
    with pytest.raises(ValueError, match="Unknown extra"):
        plan_install("nope")


# --- install ---------------------------------------------------------------


def _done(code: int, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, stdout="", stderr=stderr)


def test_install_runs_the_plan_then_imports_the_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []
    imported: list[str] = []
    monkeypatch.setattr(extras.importlib, "import_module", imported.append)
    plan = _plan(VENV)

    extras.install("litellm", plan=plan, run=lambda argv, **_k: ran.append(argv) or _done(0))

    assert ran == [list(plan.argv)]
    assert imported == ["litellm"]


def test_a_failed_command_raises_with_its_tail() -> None:
    with pytest.raises(ExtraInstallError, match="exited with 1:\nno space left"):
        extras.install("litellm", plan=_plan(VENV), run=lambda *_a, **_k: _done(1, "no space left"))


def test_an_extra_that_still_does_not_import_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(name: str) -> None:
        raise ImportError(f"no module {name}")

    monkeypatch.setattr(extras.importlib, "import_module", fail)
    with pytest.raises(ExtraInstallError, match="still does not import"):
        extras.install("litellm", plan=_plan(VENV), run=lambda *_a, **_k: _done(0))


def test_an_import_that_fails_with_any_error_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_name: str) -> None:
        raise AttributeError("module has no attribute 'x'")

    monkeypatch.setattr(extras.importlib, "import_module", broken)
    with pytest.raises(ExtraInstallError, match="still does not import"):
        extras.install("litellm", plan=_plan(VENV), run=lambda *_a, **_k: _done(0))


def test_an_installer_that_cannot_start_is_a_failure_not_a_traceback() -> None:
    def missing(*_a: object, **_k: object) -> None:
        raise FileNotFoundError("uv")

    with pytest.raises(ExtraInstallError, match="Could not run"):
        extras.install("litellm", plan=_plan(VENV), run=missing)


def test_a_print_only_plan_is_never_run() -> None:
    def run(*_a: object, **_k: object) -> None:
        raise AssertionError("ran a print-only command")

    with pytest.raises(ExtraInstallError, match="Run it yourself"):
        extras.install("litellm", plan=_plan(EDITABLE), run=run)


# --- the missing-extra error -----------------------------------------------


def _missing(monkeypatch: pytest.MonkeyPatch) -> InstallPlan:
    plan = _plan(VENV)
    monkeypatch.setattr(extras, "is_installed", lambda _extra: False)
    monkeypatch.setattr(extras, "plan_install", lambda _extra, **_k: plan)
    return plan


def test_require_names_the_extra_and_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    plan = _missing(monkeypatch)
    with pytest.raises(MissingExtraError) as caught:
        extras.require("litellm", "The litellm provider")
    message = str(caught.value)
    assert "repowise[litellm]" in message
    assert message.endswith(plan.command)
    assert caught.value.command == plan.command


def test_the_registry_refuses_litellm_without_its_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    from repowise.core.providers.llm.registry import get_provider, provider_missing_extra

    plan = _missing(monkeypatch)
    assert provider_missing_extra("litellm") == "litellm"
    with pytest.raises(MissingExtraError, match="The litellm provider needs") as caught:
        get_provider("litellm", model="groq/x", api_key="k")
    assert caught.value.command == plan.command


def test_only_litellm_ships_as_an_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    from repowise.core.providers.llm.registry import provider_missing_extra
    from repowise.core.providers.llm.specs import PROVIDER_SPECS

    _missing(monkeypatch)
    assert {n for n in PROVIDER_SPECS if provider_missing_extra(n)} == {"litellm"}


def test_the_providers_lazy_import_names_the_fix(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    from repowise.core.providers._litellm import import_litellm

    real_import = builtins.__import__

    def no_litellm(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "litellm":
            raise ImportError("No module named 'litellm'")
        return real_import(name, *args, **kwargs)

    plan = _missing(monkeypatch)
    monkeypatch.setattr(builtins, "__import__", no_litellm)
    with pytest.raises(MissingExtraError, match="Install it with") as caught:
        import_litellm()
    assert caught.value.command == plan.command


def test_the_server_refuses_litellm_without_its_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    from repowise.server.provider_config import set_active_provider

    plan = _missing(monkeypatch)
    with pytest.raises(ValueError, match=r"repowise\[litellm\]") as caught:
        set_active_provider("litellm", "groq/x")
    assert str(caught.value).endswith(plan.command)


# --- first-party plugins -----------------------------------------------------


def _plugin(method: str, tmp_path: Path, **kwargs: Any) -> InstallPlan:
    kwargs.setdefault("which", _which("uv", "pipx"))
    kwargs.setdefault("has_pip", True)
    kwargs.setdefault("writable", True)
    kwargs.setdefault("externally_managed", False)
    kwargs.setdefault("installed", ())
    return plan_plugin("repowise-sentry", method=method, python=PY, prefix=tmp_path, **kwargs)


def _receipt(tmp_path: Path, body: str) -> None:
    (tmp_path / "uv-receipt.toml").write_text(body, encoding="utf-8")


def test_a_uv_tool_plugin_goes_in_place_and_names_the_line_that_keeps_it(tmp_path: Path) -> None:
    _receipt(
        tmp_path,
        "[tool]\nrequirements = [\n"
        '  { name = "repowise", extras = ["litellm"], specifier = ">=0.63" },\n'
        '  { name = "repowise-linear" },\n]\npython = "3.12"\n'
        'entrypoints = [{ name = "repowise", install-path = "/bin/repowise", from = "repowise" }]\n',
    )
    plan = _plugin(UV_TOOL, tmp_path)
    # In place: `uv tool install` run from a running repowise breaks the tool on Windows.
    assert plan.runnable
    assert plan.argv == ("uv", "pip", "install", "--python", PY, "repowise-sentry")
    # The receipt's own list comes back whole, since `uv tool install` replaces it.
    assert plan.keep == (
        'uv tool install "repowise[litellm]>=0.63" --with repowise-linear '
        "--with repowise-sentry --python 3.12"
    )


@pytest.mark.parametrize(
    "body",
    [
        '[tool]\nrequirements = [{ name = "repowise", directory = "/src/repowise" }]\n',
        '[tool]\nrequirements = [{ name = "repowise" }]\nconstraints = [{ name = "x" }]\n',
        "not toml [",
    ],
    ids=["from-a-path", "with-constraints", "unreadable"],
)
def test_a_uv_receipt_it_cannot_write_back_names_no_keep_line(tmp_path: Path, body: str) -> None:
    _receipt(tmp_path, body)
    assert _plugin(UV_TOOL, tmp_path).keep == ""


def test_a_uv_tool_with_no_receipt_names_no_keep_line(tmp_path: Path) -> None:
    assert _plugin(UV_TOOL, tmp_path).keep == ""


def test_a_pipx_plugin_goes_in_with_the_venvs_own_pip(tmp_path: Path) -> None:
    # Its own pip targets exactly this interpreter; `pipx inject` finds a venv by
    # name in pipx's home, which may be another one.
    plan = _plugin(PIPX, tmp_path)
    assert plan.runnable and plan.keep == ""
    assert plan.argv == (PY, "-P", "-m", "pip", "install", "repowise-sentry")


def test_a_uv_keep_line_carries_the_plugins_added_in_place_before(tmp_path: Path) -> None:
    _receipt(tmp_path, '[tool]\nrequirements = [{ name = "repowise" }]\n')
    # Linear was added in place earlier, so it is in the environment and not the receipt.
    plan = _plugin(UV_TOOL, tmp_path, installed=("repowise_linear", "repowise-sentry"))
    assert plan.keep == "uv tool install repowise --with repowise_linear --with repowise-sentry"


@pytest.mark.parametrize("method", [VENV, CONDA, SYSTEM])
def test_a_pip_environment_takes_a_plugin_with_its_own_pip(tmp_path: Path, method: str) -> None:
    plan = _plugin(method, tmp_path)
    assert plan.runnable and plan.argv == (PY, "-P", "-m", "pip", "install", "repowise-sentry")


def test_a_source_checkout_never_takes_a_plugin(tmp_path: Path) -> None:
    plan = _plugin(EDITABLE, tmp_path)
    assert not plan.runnable and plan.reason == "this is a source checkout"


def test_a_source_checkout_names_its_own_copy_of_the_plugin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Before a release the plugin is not on PyPI; the checkout holds it.
    local = tmp_path / "plugins" / "repowise-sentry"
    monkeypatch.setattr(extras, "_checkout_plugin", lambda package: local)
    monkeypatch.setattr(extras, "_checkout_requirements", lambda local: (("httpx",), True))
    plan = _plugin(EDITABLE, tmp_path)
    assert not plan.runnable and plan.reason == "this is a source checkout"
    assert plan.argv == (PY, "-P", "-m", "pip", "install", "-e", str(local)) and not plan.first
    monkeypatch.setattr(extras, "_checkout_plugin", lambda package: None)
    assert _plugin(EDITABLE, tmp_path).argv == (PY, "-P", "-m", "pip", "install", "repowise-sentry")


def test_a_checkout_older_than_the_plugin_pin_installs_it_without_deps_after_its_deps(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Before the release bump the checkout says 0.63.0 and the plugin pins >=0.64,
    # which no resolver meets: the plugin goes in with --no-deps, its own deps first.
    local = tmp_path / "plugins" / "repowise-postgres"
    monkeypatch.setattr(extras, "_checkout_plugin", lambda package: local)
    monkeypatch.setattr(
        extras, "_checkout_requirements", lambda local: (("psycopg[binary]<4,>=3.1",), False)
    )
    plan = _plugin(EDITABLE, tmp_path)
    assert plan.argv == (PY, "-P", "-m", "pip", "install", "--no-deps", "-e", str(local))
    assert plan.first == f'{PY} -P -m pip install "psycopg[binary]<4,>=3.1"'
    monkeypatch.setattr(extras, "_checkout_requirements", lambda local: ((), False))
    assert _plugin(EDITABLE, tmp_path).first == ""


@pytest.mark.parametrize(
    ("running", "met"), [("0.63.0", False), ("0.64.0", True), ("0.64.0rc1", False)]
)
def test_checkout_requirements_reads_the_plugin_pin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, running: str, met: bool
) -> None:
    import importlib.metadata

    (tmp_path / "pyproject.toml").write_text(
        '[project]\ndependencies = ["repowise>=0.64", "httpx>=0.27,<1"]\n', encoding="utf-8"
    )
    monkeypatch.setattr(importlib.metadata, "version", lambda name: running)
    others, pin_met = extras._checkout_requirements(tmp_path)
    assert others == ("httpx<1,>=0.27",) and pin_met is met
    assert extras._checkout_requirements(tmp_path / "missing") == ((), False)


def test_an_installed_copy_never_takes_the_checkout_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(extras, "_checkout_plugin", lambda package: tmp_path / "x")
    assert _plugin(VENV, tmp_path).argv == (PY, "-P", "-m", "pip", "install", "repowise-sentry")


def test_checkout_plugin_comes_from_the_checkout_repowise_runs_from(
    monkeypatch, tmp_path: Path
) -> None:
    pkg = tmp_path / "plugins" / "repowise-sentry"
    pkg.mkdir(parents=True)
    monkeypatch.setattr(extras, "checkout_root", lambda: tmp_path)
    assert extras._checkout_plugin("repowise-sentry") is None  # no pyproject.toml yet
    (pkg / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    assert extras._checkout_plugin("repowise-sentry") == pkg
    assert extras._checkout_plugin("repowise-postgres") is None
    monkeypatch.setattr(extras, "checkout_root", lambda: None)
    assert extras._checkout_plugin("repowise-sentry") is None


class _Dist:
    version = "0.2.0"

    def __init__(self, name: str = "repowise-sentry") -> None:
        self.metadata = {"Name": name}


def test_install_plugin_is_proven_by_its_entry_point(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from repowise.core.registry import plugins

    ran: list[list[str]] = []
    installed: dict[str, Any] = {}

    def run(argv, **_k):
        ran.append(argv)
        installed["sentry"] = _Dist()
        return _done(0)

    monkeypatch.setattr(plugins, "plugin_distributions", lambda: dict(installed))
    plan = _plugin(VENV, tmp_path)
    assert extras.install_plugin("sentry", "repowise-sentry", plan=plan, run=run) == "0.2.0"
    assert ran == [list(plan.argv)]


def test_an_install_that_left_no_entry_point_is_a_failure(monkeypatch, tmp_path) -> None:
    from repowise.core.registry import plugins

    plan = _plugin(VENV, tmp_path)
    monkeypatch.setattr(plugins, "plugin_distributions", dict)
    with pytest.raises(ExtraInstallError, match="no repowise plugin named sentry"):
        extras.install_plugin(
            "sentry", "repowise-sentry", plan=plan, run=lambda *_a, **_k: _done(0)
        )
    # Another project's entry point of the same name is not this plugin.
    monkeypatch.setattr(plugins, "plugin_distributions", lambda: {"sentry": _Dist("other")})
    with pytest.raises(ExtraInstallError, match="from repowise-sentry"):
        extras.install_plugin(
            "sentry", "repowise-sentry", plan=plan, run=lambda *_a, **_k: _done(0)
        )


def test_a_uv_in_the_working_folder_is_not_the_one_on_path(tmp_path, monkeypatch) -> None:
    (tmp_path / ("uv.exe" if os.name == "nt" else "uv")).touch(mode=0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.curdir)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    plan = plan_packages("x", ("x",), method=UV_TOOL, python=PY)
    assert plan.reason == "uv is not on PATH"
