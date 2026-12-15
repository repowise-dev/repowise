"""How ``repowise init`` ends: ready, finished with gaps, or interrupted."""

from __future__ import annotations

from repowise.cli._exit import (
    COST_UNCONFIRMED_BUILT as COST_UNCONFIRMED_BUILT,
)
from repowise.cli._exit import (
    COST_UNCONFIRMED_KEPT as COST_UNCONFIRMED_KEPT,
)
from repowise.cli._exit import (
    exit_interrupted as exit_interrupted,
)
from repowise.cli._exit import (
    exit_on_gaps as exit_on_gaps,
)
from repowise.cli._exit import (
    failed_pages_gap as failed_pages_gap,
)
from repowise.cli._exit import (
    gap_kind as gap_kind,
)
from repowise.cli._exit import (
    run_gaps as run_gaps,
)
from repowise.cli._exit import (
    warning_kinds as warning_kinds,
)
