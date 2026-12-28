"""The type engine of the repo's GDScript files."""

from __future__ import annotations

from ..languages.godot_project import GodotProjects
from ..type_engine.engine import TypeEngine
from ..type_engine.languages.gdscript import gdscript_engine


class GDScriptTypes:
    """The type engine of the repo's GDScript files."""

    def _gdscript_engine(self) -> TypeEngine:
        """The engine that answers every GDScript call (``_LanguageCallStrategies.engine``)."""
        parsed_files = self._parsed_files  # type: ignore[attr-defined]
        files = {
            path: parsed.flow
            for path, parsed in parsed_files.items()
            if parsed.file_info.language == "gdscript" and parsed.flow is not None
        }
        return gdscript_engine(files, GodotProjects(parsed_files))
