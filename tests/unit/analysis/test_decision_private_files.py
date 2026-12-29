"""Decision mining stores no text of a private file, on any of its paths."""

from __future__ import annotations

import json
import subprocess

from repowise.core.analysis.decision_extractor import DecisionExtractor
from repowise.core.analysis.decisions import rationale_harvest as rh
from repowise.core.analysis.decisions.source_files import extract_leading_prose

# ``\n``-escaped on purpose: no line of this file reads as a marker itself.
_FILES = {
    "deploy/secrets.yaml": "# DECISION: private-one keeps the replica count at two\nreplicas: 2\n",
    "deploy/service-account-1.json": "# DECISION: private-two keeps one account per region\n",
    "src/app.py": "# DECISION: ordinary-one keeps one engine per run\nx = 1\n",
}


def _write(root) -> dict[str, bytes]:
    for rel, text in _FILES.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return {rel: text.encode() for rel, text in _FILES.items()}


async def test_markers_come_from_ordinary_files_only(tmp_path):
    source_map = _write(tmp_path)
    walked = await DecisionExtractor(repo_path=tmp_path).scan_inline_markers()
    mapped = await DecisionExtractor(
        repo_path=tmp_path, source_map=source_map
    ).scan_inline_markers()
    changed = await DecisionExtractor(repo_path=tmp_path).scan_inline_markers(
        restrict_to_files=list(_FILES)
    )
    for found in (walked, mapped, changed):
        assert [d.evidence_file for d in found] == ["src/app.py"]


def test_leading_prose_is_read_from_ordinary_files_only(tmp_path):
    _write(tmp_path)
    assert extract_leading_prose(tmp_path, "deploy/secrets.yaml") == ""
    assert "ordinary-one" in extract_leading_prose(tmp_path, "src/app.py")


def test_the_rationale_harvest_holds_ordinary_files_only(tmp_path):
    why = "# Capped at two because the shared pool has only two slots.\nreplicas: 2\n"
    for rel in ("deploy/secrets.yaml", "deploy/values.yaml"):
        (tmp_path / rel).parent.mkdir(exist_ok=True)
        (tmp_path / rel).write_text(why, encoding="utf-8")
    git = ["git", "-C", str(tmp_path), "-c", "user.name=Dev", "-c", "user.email=dev@example.com"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "seed"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    (tmp_path / ".repowise").mkdir()

    rh.refresh_rationale_store(tmp_path)

    stored = json.loads((tmp_path / ".repowise/rationale_harvest.json").read_text(encoding="utf-8"))
    assert list(stored["files"]) == ["deploy/values.yaml"]
    assert {row["path"] for row in rh.harvest_repo_rationale(tmp_path)} == {"deploy/values.yaml"}
