"""Python's HTTP client libraries, as data.

One row per library, read by the text reader (:mod:`.python_clients`), and by
wrapper confirmation and client instances (:mod:`.wrappers`). Adding a library is
one row here.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class HttpLibrary:
    """An HTTP client library, by the *module* it is imported as.

    *module_verbs*: the module itself has a function per verb, whose first
    argument is the URL (``requests.get(url)``). *clients* are the classes whose
    instances have those methods (``httpx.AsyncClient().get(url)``).
    """

    module: str
    module_verbs: bool
    clients: frozenset[str]


PYTHON_HTTP_LIBRARIES = (
    HttpLibrary("httpx", True, frozenset({"AsyncClient", "Client"})),
    HttpLibrary("httpx2", True, frozenset({"AsyncClient", "Client"})),
    HttpLibrary("requests", True, frozenset({"Session"})),
    HttpLibrary("aiohttp", False, frozenset({"ClientSession"})),
)

#: Libraries with a function per verb: ``requests.get``.
PYTHON_VERB_MODULES = frozenset(lib.module for lib in PYTHON_HTTP_LIBRARIES if lib.module_verbs)

#: Functions that request the URL they are called with, whatever module binds them.
PYTHON_HTTP_FUNCTIONS = frozenset({"urlopen"})  # stdlib
