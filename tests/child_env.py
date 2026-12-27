"""The environment for a child Python that imports ``tests``."""

from __future__ import annotations

import os
from pathlib import Path


def child_env_with_tests() -> dict[str, str]:
    """Names the repo root: importing the CLI takes the working folder off a child's path."""
    path = [str(Path(__file__).parents[1]), os.environ.get("PYTHONPATH", "")]
    return {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, path))}
