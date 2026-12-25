"""``Properties/launchSettings.json``: the ports of this machine a .NET project listens on.

Every ``applicationUrl`` of the file and IIS Express's ``sslPort`` name one. They
place a gateway's ``http://localhost:5120`` (:data:`.base.LOCAL`) in the project's folder.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

from .base import PORT, Claim, ServiceNameSource, SourceFile, local_name
from .json_config import field, load_json_config


def _urls(config: Any) -> Iterator[str]:
    profiles = field(config, "profiles")
    iis = field(field(config, "iissettings"), "iisexpress")
    for section in (iis, *(profiles.values() if isinstance(profiles, dict) else ())):
        urls = field(section, "applicationurl")
        if isinstance(urls, str):
            yield from urls.split(";")
    yield f"https://localhost:{field(iis, 'sslport')}"


def read(file: SourceFile) -> Iterable[Claim]:
    for name in sorted({local_name(url) for url in _urls(load_json_config(file.text))} - {""}):
        yield Claim(name=name, kind=PORT, at=file.path.parent.parent)


SOURCE = ServiceNameSource(
    name="dotnet_launch_settings",
    filenames=("launchSettings.json",),
    under=frozenset({"properties"}),
    read=read,
)
