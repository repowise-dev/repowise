"""repowise CLI package.

Entry point: ``repowise`` command (defined in repowise.cli.main).
Gives you and your coding agent this repo's dependency graph, git
history and recorded decisions, so your agent reads less and answers
from evidence. Also dead code, code health and generated documentation.
"""

from repowise.cli._stdio import _ensure_utf8_stdio
from repowise.core.programs import look_outside_the_working_folder

# Reconfigure stdout/stderr to UTF-8 with ``errors="replace"`` before any
# Rich Console is constructed downstream. Without this, Windows shells
# defaulting to cp1252 crash ``repowise init`` (and any other Rich-driven
# command) mid-pipeline when a non-ASCII glyph like ``↳`` or ``✓`` is
# printed — see issue #271. Safe and silent on Linux/macOS where stdio
# is already UTF-8.
_ensure_utf8_stdio()

# Here, since every entry point (CLI, MCP server, web server, hooks) imports this
# package before it starts any process.
look_outside_the_working_folder()

__version__ = "0.66.0"
