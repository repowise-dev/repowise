from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core.workspace import breaking_change, contracts
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from repowise.core.workspace.update import analysis_config_changed, phases, run_cross_repo_hooks


@pytest.mark.parametrize("failed_write", ["stage", "report", "publish"])
def test_retry_keeps_the_removed_endpoint(tmp_path: Path, monkeypatch, failed_write: str) -> None:
    config = WorkspaceConfig(repos=[RepoEntry(path=name, alias=name) for name in ("api", "web")])
    config.save(tmp_path)
    for entry in config.repos:
        (tmp_path / entry.path / ".repowise").mkdir(parents=True)
    monkeypatch.setattr(phases, "_refresh_member_routes", AsyncMock(return_value=True))
    server = tmp_path / "api" / "server.js"
    routes = (
        "const express = require('express');\nconst app = express();\napp.get('/status', status);\n"
    )
    server.write_text(routes + "app.get('/orders', list);\n")
    (tmp_path / "web" / "client.js").write_text(
        "import axios from 'axios';\naxios.get('/orders');\n"
    )
    asyncio.run(run_cross_repo_hooks(config, tmp_path, ["api", "web"]))
    baseline = contracts.contract_store_path(tmp_path).read_bytes()
    initial = contracts.load_contract_store(tmp_path)
    assert initial is not None and len(initial.contract_links) == 1

    server.write_text(routes)
    pending = contracts.pending_contract_store_path(tmp_path)

    def fail_write(*args):
        raise OSError("cannot write the workspace artifact")

    with monkeypatch.context() as fault:
        if failed_write == "stage":
            fault.setattr(contracts, "write_contract_store", fail_write)
        elif failed_write == "report":
            fault.setattr(breaking_change, "save_breaking_change_report", fail_write)
        else:
            fault.setattr(contracts, "publish_pending_contract_store", fail_write)
        asyncio.run(run_cross_repo_hooks(config, tmp_path, ["api"]))
    assert pending.is_file()
    assert analysis_config_changed(config, tmp_path)
    phases.stamp_analysis_config(config, tmp_path)
    assert analysis_config_changed(config, tmp_path)
    assert contracts.contract_store_path(tmp_path).read_bytes() == baseline
    runner = CliRunner()
    args = ["workspace", "check", str(tmp_path)]
    result = runner.invoke(cli, [*args, "--json"])
    assert result.exit_code == 1, result.output
    data = json.loads(result.output)
    assert data["breaking_changes_pending"] is True
    assert data["breaking_changes_available"] is False
    assert data["breaking_changes_generated_at"] is None
    text = runner.invoke(cli, args)
    assert text.exit_code == 1
    assert "Contract comparison incomplete" in text.output
    assert runner.invoke(cli, [*args, "--no-breaking"]).exit_code == 0

    asyncio.run(run_cross_repo_hooks(config, tmp_path, []))
    report = breaking_change.load_breaking_change_report(tmp_path)
    assert report is not None
    assert [(c.kind, c.contract_id) for c in report.changes] == [
        ("removed_endpoint", "http::GET::/orders")
    ]
    assert [c.repo for c in report.changes[0].impacted_consumers] == ["web"]
    current = contracts.load_contract_store(tmp_path)
    assert current is not None and not current.contract_links
    result = runner.invoke(cli, [*args, "--json"])
    assert result.exit_code == 1, result.output
    assert json.loads(result.output)["breaking_changes_available"] is True
    assert not pending.exists()
    assert not analysis_config_changed(config, tmp_path)


def test_removing_a_member_settles_a_pending_comparison(tmp_path: Path) -> None:
    from repowise.core.workspace.system_graph import SystemGraph, save_system_graph

    config = WorkspaceConfig(repos=[RepoEntry(path=name, alias=name) for name in ("api", "web")])
    save_system_graph(SystemGraph(), tmp_path)
    phases.stamp_analysis_config(config, tmp_path)
    pending = contracts.pending_contract_store_path(tmp_path)
    pending.touch()
    config.remove_repo("web")
    config.save(tmp_path)
    assert analysis_config_changed(config, tmp_path)
    asyncio.run(run_cross_repo_hooks(config, tmp_path, []))
    assert not pending.exists()
    assert not analysis_config_changed(config, tmp_path)
    assert not phases._stamp_path(tmp_path).exists()

    result = CliRunner().invoke(cli, ["workspace", "check", str(tmp_path), "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert not data["breaking_changes_available"]
    assert "breaking_changes_pending" not in data
