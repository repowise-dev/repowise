""".env persistence — save/load API keys in .repowise/.env."""

from __future__ import annotations

from pathlib import Path

# Shared with core, which resolves plugin settings per repository the same way.
from repowise.core.repo_env import load_dotenv, repo_environ


def _save_key_to_dotenv(repo_path: Path, env_var: str, value: str) -> bool:
    """Append or update a key in ``<repo>/.repowise/.env``; ``True`` when it replaced one.

    Thin wrapper over the shared core writer so the CLI and the server persist
    keys through one implementation (see ``core.repo_config.save_repo_env_key``).
    """
    from repowise.core.repo_config import save_repo_env_key

    return save_repo_env_key(repo_path, env_var, value)


__all__ = ["_save_key_to_dotenv", "load_dotenv", "repo_environ"]
