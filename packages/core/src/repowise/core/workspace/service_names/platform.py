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

#: What a CDK app that ships code of its own keeps it in.
_CDK_CODE = ("src", "lambda", "lambdas", "functions", "handlers", "Dockerfile")


def _folder(file: SourceFile) -> Iterable[Workload]:
    yield Workload(name=file.path.parent.name.lower(), at=file.path.parent)


def _cdk(file: SourceFile) -> Iterable[Workload]:
    # Without code to ship beside it, a CDK folder only describes what another one runs.
    folder = file.path.parent
    if any((folder / name).exists() for name in _CDK_CODE):
        yield from _folder(file)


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
    filenames=("fly.toml", "wrangler.toml", "wrangler.jsonc", "vercel.json"),
    read=_folder,
)
CDK = ServiceNameSource(name="cdk", filenames=("cdk.json",), read=_cdk)
