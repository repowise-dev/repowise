"""Java's HTTP client classes that :mod:`..library_calls` reads, as data.

The text reader (:mod:`.java_clients`) has the shapes of more libraries. A row
here needs the calls on the class in the index, by class and method.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class HttpClientClass:
    """A client class by its full name.

    *methods* that request the URL they are given first, with the verb each
    sends. *by_verb* are those that are given the verb second.
    """

    name: str
    #: What a contract calls it, as the text reader does.
    client: str
    methods: dict[str, str]
    by_verb: frozenset[str]


_REST_TEMPLATE = {
    "getForObject": "get",
    "getForEntity": "get",
    "headForHeaders": "head",
    "postForObject": "post",
    "postForEntity": "post",
    "postForLocation": "post",
    "patchForObject": "patch",
    "optionsForAllow": "options",
    "put": "put",
    "delete": "delete",
}

JAVA_HTTP_CLIENTS = {
    f"org.springframework.web.client.{name}": HttpClientClass(
        name, "resttemplate", _REST_TEMPLATE, frozenset({"exchange", "execute"})
    )
    for name in ("RestTemplate", "RestOperations")
}
