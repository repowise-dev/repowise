"""One ``CliRunner`` that keeps stdout and stderr apart on every supported click."""

from __future__ import annotations

import inspect
from typing import Any

from click.testing import CliRunner


def split_runner(**kwargs: Any) -> CliRunner:
    """A runner whose ``result.stdout`` never holds stderr.

    Click before 8.2 mixes them unless told not to; 8.2 dropped the argument and
    always splits. Read ``stdout``, not ``output``: from 8.2 that is both streams.
    """
    if "mix_stderr" in inspect.signature(CliRunner.__init__).parameters:
        kwargs["mix_stderr"] = False
    return CliRunner(**kwargs)
