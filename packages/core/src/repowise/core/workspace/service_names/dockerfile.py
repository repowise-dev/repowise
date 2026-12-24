"""Dockerfile ``ENV``: the addresses an image's defaults give its env keys.

``ENV CATALOGUE_HOST=catalogue`` makes ``CATALOGUE_HOST`` a reference to the
host ``catalogue``, as a compose ``environment`` entry does; an nginx template
or a consumer's ``${CATALOGUE_HOST}`` resolves through it. Both the
``KEY=value ...`` and the legacy ``KEY value`` forms are read, and only values
:func:`.base.host_of` reads as addresses. A compose or deploy value that sets
the same key to another host makes the key ambiguous, so it is dropped rather
than resolved to the image default.

The file is also an :class:`.base.Image`: what it is built from, the program it
starts, the ports it exposes and what it copies in.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from .base import Claim, Image, ServiceNameSource, SourceFile, env_claims, port_numbers

_CONTINUATION_RE = re.compile(r"\\\r?\n")
_ENV_RE = re.compile(r"^[ \t]*ENV\s+(.+)$", re.IGNORECASE | re.MULTILINE)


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
    r"^[ \t]*FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?", re.IGNORECASE | re.MULTILINE
)
_START_RE = re.compile(r"^[ \t]*(ENTRYPOINT|CMD)\s+(.+)$", re.IGNORECASE | re.MULTILINE)
_EXPOSE_RE = re.compile(r"^[ \t]*EXPOSE\s+(.+)$", re.IGNORECASE | re.MULTILINE)
_WORKDIR_RE = re.compile(r"^[ \t]*WORKDIR\s+(\S+)", re.IGNORECASE | re.MULTILINE)
_COPY_RE = re.compile(r"^[ \t]*(?:COPY|ADD)\s+((?:--\S+\s+)*)(.+)$", re.IGNORECASE | re.MULTILINE)
_COPY_FROM_RE = re.compile(r"--from=(\S+)")
_LIST_MARKS_RE = re.compile(r'[\[\]",]+')


@dataclass(frozen=True)
class _Stage:
    base: str
    name: str
    body: str

    def copies(self) -> Iterator[str]:
        """What it copies from the build context, ``""`` for all of it."""
        for flags, args in _COPY_RE.findall(self.body):
            if _COPY_FROM_RE.search(flags):
                continue
            for source in _words(args)[:-1]:
                path = posixpath.normpath(source.lstrip("/"))
                if "$" not in source and "://" not in source and not path.startswith(".."):
                    yield "" if path == "." else path

    def copied_stages(self) -> list[str]:
        found = (_COPY_FROM_RE.search(flags) for flags, _ in _COPY_RE.findall(self.body))
        return [m[1].lower() for m in found if m]


def _words(args: str) -> list[str]:
    return _LIST_MARKS_RE.sub(" ", args).split()


def _stages(text: str) -> list[_Stage]:
    found = list(_FROM_RE.finditer(text))
    ends = [m.start() for m in found[1:]] + [len(text)]
    return [
        _Stage(m[1], (m[2] or "").lower(), text[m.end() : end])
        for m, end in zip(found, ends, strict=True)
    ]


def _built_from(stages: list[_Stage], stage: _Stage) -> list[_Stage]:
    """*stage* and those it starts from, itself first."""
    chain = [stage]
    for before in reversed(stages[: stages.index(stage)]):
        if before.name and before.name == chain[-1].base.lower():
            chain.append(before)
    return chain


def _taken(stages: list[_Stage], shipped: list[_Stage]) -> list[_Stage]:
    """The stages the *shipped* ones copy from, with what those are built from."""
    found = list(shipped)
    for stage in found:  # grows while it is read
        for name in stage.copied_stages():
            source = next((s for s in stages if s.name == name), None)
            if source is None and name.isdecimal() and int(name) < len(stages):
                source = stages[int(name)]  # ``--from=0`` is the first one
            if source is not None:
                found += [s for s in _built_from(stages, source) if s not in found]
    return found[len(shipped) :]


def _image(text: str) -> Image | None:
    # What ships is the last stage and the stages it starts from, not those it copies from.
    stages = _stages(text)
    if not stages:
        return None
    shipped = _built_from(stages, stages[-1])
    ports: list[str] = []
    starts: dict[str, str] = {}
    for stage in shipped:
        if "ENTRYPOINT" not in starts:  # one set later drops the CMD it started with
            own = {word.upper(): args for word, args in _START_RE.findall(stage.body)}
            starts = {**own, **starts}
        ports += [
            p.split("/", 1)[0] for line in _EXPOSE_RE.findall(stage.body) for p in line.split()
        ]
    command = " ".join(starts[word] for word in ("ENTRYPOINT", "CMD") if word in starts)
    workdirs = (_WORKDIR_RE.findall(stage.body) for stage in shipped)
    return Image(
        base=shipped[-1].base,
        command=" ".join(_words(command)),
        ports=port_numbers(ports),
        workdir=next((found[-1] for found in workdirs if found), ""),
        copies=tuple(dict.fromkeys(c for s in shipped for c in s.copies())),
        stage_copies=tuple(dict.fromkeys(c for s in _taken(stages, shipped) for c in s.copies())),
    )


def read(file: SourceFile) -> Iterable[Claim | Image]:
    text = _CONTINUATION_RE.sub(" ", file.text)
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
