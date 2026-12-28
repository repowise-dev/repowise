"""Which paths of a checkout are private, as written and as the disk resolves them."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from repowise.core.ingestion.source_view import DiskSource
from repowise.core.private_paths import is_private_path, servable_path

PRIVATE = [
    ".env",
    ".ENV",
    "config/.env.production",
    "config/.env.local.bak",
    ".env.example.local",
    "deploy/id_rsa",
    "deploy/ID_ED25519",
    "deploy/id_ed25519_sk",
    "id_ecdsa_sk",
    "ops/secrets.yaml",
    "ops/Secrets.json",
    ".git",
    ".git/config",
    "sub/.git/config",
    ".GIT/config",
    ".repowise/.env",
    ".repowise/config.yaml",
    ".env.",
    ".env ",
    ".env. .",
    ".env::$DATA",
    ".repowise /config.yaml",
    ".git::$INDEX_ALLOCATION/config",
    "config\\.env",
    ".g\u200cit/config",
    ".envrc",
    ".env-prod",
    ".env_local",
    "deploy/prod.env",
    "web/.npmrc",
    ".pypirc",
    ".netrc",
    "_netrc",
    ".pgpass",
    ".git-credentials",
    "home/.aws/credentials",
    "home/.docker/config.json",
    "home\\.kube\\config",
    "www/.htpasswd",
    "service-account.json",
    "ops/serviceAccountKey.json",
    "infra/prod.tfvars",
    "infra/terraform.tfvars.json",
    "config/master.key",
    "tls/server.key",
    "tls/server.pem",
    "deploy/id_rsa.bak",
    "deploy/id_rsa~",
    "deploy/secret.yaml",
    "secrets.toml",
    ".streamlit/secrets.toml",
    "home/.aws/credentials.bak",
    "home/.kube/config.old",
    "home/.docker/config.json~",
    "k8s/base/secret.yaml",
    "k8s/templates/secret.yaml",
    "src/charting/templates/secret.yaml",
    "templates/charts/secret.yaml",
    "charts/api/templates/tls.key",
    "templates/.env",
    "ops/language.key",
]
ORDINARY = [
    ".env.example",
    ".env.sample",
    ".ENV.Template",
    "config/.env.production.example",
    ".github/workflows/ci.yml",
    ".gitignore",
    ".gitattributes",
    ".repowiseIgnore",
    "docs/environment.md",
    "src/env.py",
    "secrets.py",
    "src/secrets/store.py",
    "src/id_rsa.py",
    "deploy/id_rsa.pub",
    "src/caf\u00e9.py",
    "a:b.py",
    ".env-example",
    "example.env",
    "infra/example.tfvars",
    "infra/terraform.tfvars.example",
    ".npmrc.sample",
    "secrets.template.yaml",
    "secret.go",
    "src/key.ts",
    "src/pem.py",
    "locales/en/keys.json",
    "docs/secrets.md",
    "docs/service-account.md",
    "config/credentials",
    "src/config.json",
    "kube/config",
    "docker-compose.yml",
    "infra/main.tf",
    "charts/api/templates/secret.yaml",
    "charts/api/templates/auth/secrets.yml",
    "deploy/helm/api/templates/secret.yaml",
    "helm-charts/api/templates/secret.yaml",
    "schemas/service-account.schema.json",
    "schemas/secrets.schema.json",
    "app/locales/en.key",
    "i18n/de/messages.key",
]


@pytest.mark.parametrize("rel", PRIVATE)
def test_private(rel):
    assert is_private_path(rel)


@pytest.mark.parametrize("rel", ORDINARY)
def test_ordinary(rel):
    assert not is_private_path(rel)


def _write(root: Path, rel: str, text: str = "value-1\n") -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text, encoding="utf-8")


def test_the_written_and_the_resolved_path_are_judged(tmp_path):
    for rel in (".repowise/.env", ".env", "src/a.py", ".env.example"):
        _write(tmp_path, rel)
    for rel in ("./.repowise/../.repowise/.env", "src/../.env", "../outside.py", str(tmp_path / ".env")):
        assert servable_path(tmp_path, rel) is None, rel
    for rel in ("src/a.py", ".env.example", "src/../src/a.py", str(tmp_path / "src/a.py")):
        assert servable_path(tmp_path, rel) is not None, rel


def test_the_answer_does_not_depend_on_the_file_being_there(tmp_path):
    assert servable_path(tmp_path, ".env") is None
    assert servable_path(tmp_path, "src/missing.py") is not None


def test_a_checkout_inside_a_folder_with_a_private_name(tmp_path):
    root = tmp_path / ".repowise" / "checkouts" / "app"
    _write(root, "src/a.py")
    _write(root, ".env")
    assert servable_path(root, "src/a.py") is not None
    assert servable_path(root, str(root / "src" / "a.py")) is not None
    assert servable_path(root, str(root / ".env")) is None


def test_a_link_is_judged_by_what_it_opens(tmp_path):
    _write(tmp_path, ".env")
    _write(tmp_path, ".git/config")
    try:
        (tmp_path / "notes.txt").symlink_to(tmp_path / ".env")
        (tmp_path / "linked").symlink_to(tmp_path / ".git", target_is_directory=True)
    except OSError:
        pytest.skip("this user cannot create symlinks")
    assert servable_path(tmp_path, "notes.txt") is None
    assert servable_path(tmp_path, "linked/config") is None


def test_the_git_file_of_a_worktree(tmp_path):
    _write(tmp_path, ".git", "gitdir: /elsewhere\n")
    assert servable_path(tmp_path, ".git") is None


@pytest.mark.skipif(os.name != "nt", reason="short names are a Windows feature")
def test_a_short_name_is_the_file_it_opens(tmp_path):
    import ctypes

    _write(tmp_path, ".repowise/config.yaml")
    buffer = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetShortPathNameW(str(tmp_path / ".repowise"), buffer, 1024)
    short = Path(buffer.value).name
    if short.casefold() == ".repowise":
        pytest.skip("this volume keeps no short names")
    assert servable_path(tmp_path, f"{short}/config.yaml") is None


def test_a_source_view_reads_and_greps_ordinary_files_only(tmp_path):
    for rel in (".env", ".env.example", "app.py", "deploy/secrets.yaml"):
        _write(tmp_path, rel, "MODE_NAME=1\n")
    git = ["git", "-C", str(tmp_path), "-c", "user.name=Dev", "-c", "user.email=dev@example.com"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-f", "."], check=True, capture_output=True)
    source = DiskSource(tmp_path)
    assert source.read(".env") is None
    assert source.read(".env.example") == "MODE_NAME=1\n"
    assert [path for path, _, _ in source.grep("MODE_NAME", limit=2)] == [".env.example", "app.py"]
