"""Dockerfile ``ENV``: the addresses an image's defaults give its env keys.

``ENV CATALOGUE_HOST=catalogue`` makes ``CATALOGUE_HOST`` a reference to the
host ``catalogue``, as a compose ``environment`` entry does; an nginx template
or a consumer's ``${CATALOGUE_HOST}`` resolves through it. Both the
``KEY=value ...`` and the legacy ``KEY value`` forms are read, and only values
:func:`.base.host_of` reads as addresses. A compose or deploy value that sets
the same key to another host makes the key ambiguous, so it is dropped rather
than resolved to the image default.

The file is also an :class:`.base.Image`: what it is built from, the program it
starts and the ports it exposes.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable, Iterator

from .base import Claim, Image, ServiceNameSource, SourceFile, env_claims, port_numbers

# Docker drops these first, so one neither ends a continued line nor is continued.
_COMMENT_RE = re.compile(r"^[ \t]*#.*\n?", re.MULTILINE)
_CONTINUATION_RE = re.compile(r"\\\r?\n")
_ENV_RE = re.compile(r"^\s*ENV\s+(.+)$", re.IGNORECASE | re.MULTILINE)


def _pairs(args: str) -> Iterator[tuple[str, str]]:
    try:
        words = shlex.split(args, comments=False)
    except ValueError:
        return
    if not words:
        return
    if "=" not in words[0]:
        yield words[0], " ".join(words[1:])  # legacy ``ENV KEY value``
        return
    for word in words:
        key, sep, value = word.partition("=")
        if sep:
            yield key, value


_FROM_RE = re.compile(
    r"^\s*FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?", re.IGNORECASE | re.MULTILINE
)
_START_RE = re.compile(r"^\s*(ENTRYPOINT|CMD)\s+(.+)$", re.IGNORECASE | re.MULTILINE)
_EXPOSE_RE = re.compile(r"^\s*EXPOSE\s+(.+)$", re.IGNORECASE | re.MULTILINE)


def _image(text: str) -> Image | None:
    # What ships is the last stage and the stages it starts from, not those it copies from.
    stage: re.Match[str] | None = None
    before = list(_FROM_RE.finditer(text))
    end = len(text)
    ports: list[str] = []
    starts: dict[str, str] = {}
    while before and (stage is None or before[-1].group(2)):
        found = before.pop()
        body, end = text[found.end() : end], found.start()
        if stage is not None and (found.group(2) or "").lower() != stage.group(1).lower():
            continue
        stage = found
        if "ENTRYPOINT" not in starts:  # one set later drops the CMD it started with
            own = {word.upper(): args for word, args in _START_RE.findall(body)}
            starts = {**own, **starts}
        ports += [p.split("/", 1)[0] for line in _EXPOSE_RE.findall(body) for p in line.split()]
    if stage is None:
        return None
    command = " ".join(starts[word] for word in ("ENTRYPOINT", "CMD") if word in starts)
    return Image(
        base=stage.group(1),
        command=" ".join(re.sub(r'[\[\]",]+', " ", command).split()),
        ports=port_numbers(ports),
    )


def read(file: SourceFile) -> Iterable[Claim | Image]:
    text = _CONTINUATION_RE.sub(" ", _COMMENT_RE.sub("", file.text))
    if (image := _image(text)) is not None:
        yield image
    for m in _ENV_RE.finditer(text):
        yield from env_claims(_pairs(m.group(1)))


SOURCE = ServiceNameSource(
    name="dockerfile_env",
    filenames=("Dockerfile", "Dockerfile.*", "*.Dockerfile"),
    marker="FROM",
    read=read,
)
