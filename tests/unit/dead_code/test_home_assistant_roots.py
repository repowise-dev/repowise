"""Home Assistant loads an integration's platform modules and config flow by convention.

The integration's ``__init__.py`` forwards the platforms a ``PLATFORMS`` list names,
and Home Assistant imports ``<integration>/<platform>.py`` for each one. It imports
``config_flow.py`` when ``manifest.json`` sets ``config_flow`` to true. No source
writes those imports, so the files must be roots.

Built through the real traverse -> parse -> graph -> framework-edges path, like
``test_python_job_roots.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

_BASE = "custom_components/demo_hub"

_MANIFEST = {
    "domain": "demo_hub",
    "name": "Demo Hub",
    "config_flow": True,
    "version": "1.0.0",
}

_INIT = (
    "from homeassistant.const import Platform\n\n"
    "from .const import DOMAIN\n\n"
    "PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.SWITCH]\n\n\n"
    "async def async_setup_entry(hass, entry):\n"
    "    hass.data.setdefault(DOMAIN, {})\n"
    "    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)\n"
    "    return True\n"
)

_PLATFORM = (
    "from .const import DOMAIN\n\n\n"
    "async def async_setup_entry(hass, entry, async_add_entities):\n"
    "    async_add_entities([])\n"
)

_CONFIG_FLOW = (
    "from homeassistant import config_entries\n\n"
    "from .const import DOMAIN\n\n\n"
    "class HubConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):\n"
    "    VERSION = 1\n"
)


def _layout(manifest: dict[str, object] | None = None, init: str = _INIT) -> dict[str, str]:
    return {
        f"{_BASE}/manifest.json": json.dumps(manifest or _MANIFEST),
        f"{_BASE}/__init__.py": init,
        f"{_BASE}/const.py": 'DOMAIN = "demo_hub"\n',
        f"{_BASE}/sensor.py": _PLATFORM,
        f"{_BASE}/switch.py": _PLATFORM,
        f"{_BASE}/config_flow.py": _CONFIG_FLOW,
        f"{_BASE}/unused_helper.py": "def unused():\n    return 1\n",
    }


def _findings(repo: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    builder = GraphBuilder(repo)
    parser = ASTParser()
    source_map: dict[str, bytes] = {}
    for fi in FileTraverser(repo).traverse():
        src = Path(fi.abs_path).read_bytes()
        builder.add_file(parser.parse_file(fi, src))
        source_map[fi.path] = src
    builder.set_source_map(source_map)
    builder.build()
    builder.add_framework_edges([])
    report = DeadCodeAnalyzer(
        builder.graph(),
        {},
        parsed_files=builder._parsed_files,
        source_map=source_map,
        repo_root=repo,
    ).analyze({"detect_unused_internals": False})
    return {(f.kind.value, f.symbol_name or f.file_path) for f in report.findings}


def _unreachable(findings: set[tuple[str, str]]) -> set[str]:
    return {name for kind, name in findings if kind == "unreachable_file"}


def test_platform_modules_and_config_flow_are_not_dead(tmp_path: Path) -> None:
    findings = _findings(tmp_path, _layout())
    unreachable = _unreachable(findings)
    assert f"{_BASE}/sensor.py" not in unreachable
    assert f"{_BASE}/switch.py" not in unreachable
    assert f"{_BASE}/config_flow.py" not in unreachable
    assert ("unused_export", "HubConfigFlow") not in findings


def test_an_unused_module_in_the_integration_is_still_reported(tmp_path: Path) -> None:
    assert f"{_BASE}/unused_helper.py" in _unreachable(_findings(tmp_path, _layout()))


def test_a_platform_the_list_does_not_name_is_still_reported(tmp_path: Path) -> None:
    init = _INIT.replace("[Platform.SENSOR, Platform.SWITCH]", "[Platform.SENSOR]")
    unreachable = _unreachable(_findings(tmp_path, _layout(init=init)))
    assert f"{_BASE}/sensor.py" not in unreachable
    assert f"{_BASE}/switch.py" in unreachable


def test_string_platform_names_are_read(tmp_path: Path) -> None:
    init = _INIT.replace("[Platform.SENSOR, Platform.SWITCH]", '["sensor", "switch"]')
    unreachable = _unreachable(_findings(tmp_path, _layout(init=init)))
    assert f"{_BASE}/sensor.py" not in unreachable
    assert f"{_BASE}/switch.py" not in unreachable


def test_config_flow_without_the_manifest_flag_is_still_reported(tmp_path: Path) -> None:
    manifest = {k: v for k, v in _MANIFEST.items() if k != "config_flow"}
    unreachable = _unreachable(_findings(tmp_path, _layout(manifest=manifest)))
    assert f"{_BASE}/config_flow.py" in unreachable


def test_platforms_built_at_runtime_are_not_guessed(tmp_path: Path) -> None:
    init = _INIT.replace("[Platform.SENSOR, Platform.SWITCH]", "build_platforms()")
    unreachable = _unreachable(_findings(tmp_path, _layout(init=init)))
    assert f"{_BASE}/sensor.py" in unreachable
    assert f"{_BASE}/switch.py" in unreachable


def test_a_manifest_without_a_domain_is_not_an_integration(tmp_path: Path) -> None:
    manifest = {k: v for k, v in _MANIFEST.items() if k != "domain"}
    unreachable = _unreachable(_findings(tmp_path, _layout(manifest=manifest)))
    assert f"{_BASE}/sensor.py" in unreachable
    assert f"{_BASE}/config_flow.py" in unreachable
