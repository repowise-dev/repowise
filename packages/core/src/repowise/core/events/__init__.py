"""Component snapshots per index run, and typed events diffed from them.

Each index run stores component-level facts (:mod:`.snapshot`) under the
analyzer and parser stamp it ran with. Two consecutive runs with the same
stamp diff into typed occurrences (:mod:`.diff`), stored as events
(:mod:`.store`) and handed to the ``event-sink`` seam (:mod:`.sinks`) in
their CloudEvents form (:mod:`.model`). A run also stores repository-wide
facts (high security and health findings, the current health snapshot), which
diff into the file-level kinds. ``new_error_group`` is recorded when runtime
evidence stores a production error run (:func:`.store.record_error_groups`).
"""

from __future__ import annotations

from repowise.core.events.model import KINDS, EngineEvent, EventKind, to_cloudevent

__all__ = ["KINDS", "EngineEvent", "EventKind", "to_cloudevent"]
