"""Files that deploy the folder they are in: SAM, Procfile, Fly, Cloudflare, Vercel, CDK.

A SAM template with functions is one program: its functions ship and change
together. A Procfile line is one each. The others say only that this folder is
deployed.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from .base import ServiceNameSource, SourceFile, Workload

_PROCESS_RE = re.compile(r"^([A-Za-z][\w-]*):[ \t]*(\S.*)$", re.MULTILINE)


def _folder(file: SourceFile) -> Iterable[Workload]:
    yield Workload(name=file.path.parent.name.lower(), at=file.path.parent)


def _procfile(file: SourceFile) -> Iterable[Workload]:
    for name, command in _PROCESS_RE.findall(file.text):
        yield Workload(
            name=name.lower(),
            at=file.path.parent,
            command=command.strip(),
            once=name.lower() == "release",
        )


SAM = ServiceNameSource(
    name="sam",
    filenames=("template.yaml", "template.yml", "sam.yaml", "sam.yml"),
    marker="AWS::Serverless::Function",
    read=_folder,
)
PROCFILE = ServiceNameSource(name="procfile", filenames=("Procfile",), read=_procfile)
PLATFORM = ServiceNameSource(
    name="platform",
    filenames=("fly.toml", "wrangler.toml", "wrangler.jsonc", "vercel.json", "cdk.json"),
    read=_folder,
)
