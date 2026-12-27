"""Spring Cloud Stream bindings: YAML destinations joined with StreamBridge.send.

In Spring Cloud Stream, a binding's destination lives in YAML config
(``spring.cloud.stream.bindings.<name>.destination: orders``), while the code
either defines a functional bean or calls ``streamBridge.send("<binding>", ...)``.
This dialect collects bindings and ``StreamBridge.send`` sites across the repo
via ``repo_pass`` and emits contracts once the whole repo has been scanned.
A binding without a ``destination`` produces no contract.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

import yaml

from repowise.core.workspace.contracts import TOPIC_KIND_TOPIC
from repowise.core.workspace.origins import ContractOrigin

from ..calls import call_sites
from ..langs import JAVA, KOTLIN
from ..strings import Arg
from .dialect import TopicCall, topic_contract

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

_BROKER = "cloud_stream"
_YAML_EXTENSIONS = frozenset({".yaml", ".yml"})
_CODE_EXTENSIONS = JAVA | KOTLIN
_BINDING_DIR_RE = re.compile(r"^.+-(?P<dir>in|out)-\d+$")
_STREAM_BRIDGE_CALL = (
    TopicCall(
        head=re.compile(r"\.\s*send\s*\("),
        role="provider",
        label="StreamBridge.send",
        extensions=_CODE_EXTENSIONS,
        name=Arg(pos=0),
        kind=TOPIC_KIND_TOPIC,
        origin=ContractOrigin.ROUTE_REGISTRATION,
        requires=("StreamBridge",),
    ),
)
_DEST_RE_CACHE: dict[str, re.Pattern[str]] = {}


def _valid_destination(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    dest = value.strip()
    if not dest or "${" in dest:
        return None
    return dest


def _extract_bindings(doc: object) -> list[tuple[str, str]]:
    """Return ``(binding_name, destination)`` pairs from a Spring YAML document."""
    if not isinstance(doc, dict):
        return []
    spring = doc.get("spring")
    cloud = spring.get("cloud") if isinstance(spring, dict) else None
    stream = cloud.get("stream") if isinstance(cloud, dict) else None
    bindings = stream.get("bindings") if isinstance(stream, dict) else None
    if not isinstance(bindings, dict):
        return []
    out: list[tuple[str, str]] = []
    for name, cfg in bindings.items():
        if not isinstance(name, str) or not isinstance(cfg, dict):
            continue
        dest = _valid_destination(cfg.get("destination"))
        if dest:
            out.append((name, dest))
    return out


def _dest_offset(content: str, dest: str, start: int = 0) -> int:
    pattern = _DEST_RE_CACHE.get(dest)
    if pattern is None:
        pattern = re.compile(rf"^\s*destination\s*:\s*['\"]?{re.escape(dest)}", re.M)
        _DEST_RE_CACHE[dest] = pattern
    match = pattern.search(content, start)
    return match.start() if match else start


@dataclass(frozen=True)
class _BindingSite:
    ctx: ScanContext
    name: str
    destination: str
    offset: int


@dataclass(frozen=True)
class _BridgeSite:
    ctx: ScanContext
    binding: str
    offset: int


class _CloudStreamPass:
    def __init__(self) -> None:
        self.bindings: dict[str, _BindingSite] = {}
        self.binding_sites: list[_BindingSite] = []
        self.bridge_sites: list[_BridgeSite] = []

    def scan(self, ctx: ScanContext) -> None:
        if ctx.suffix in _YAML_EXTENSIONS:
            if "destination" not in ctx.content:
                return
            try:
                docs = list(yaml.safe_load_all(ctx.content))
            except (yaml.YAMLError, RecursionError):
                return
            cursor = 0
            for doc in docs:
                for name, dest in _extract_bindings(doc):
                    offset = _dest_offset(ctx.content, dest, cursor)
                    cursor = max(cursor, offset + 1)
                    site = _BindingSite(ctx=ctx, name=name, destination=dest, offset=offset)
                    self.binding_sites.append(site)
                    self.bindings.setdefault(name, site)
            return

        if ctx.suffix in _CODE_EXTENSIONS and "StreamBridge" in ctx.content:
            for call, args, match, strings in call_sites(ctx, _STREAM_BRIDGE_CALL):
                names, _ = strings.resolve(args, call.name)
                for binding in names:
                    if binding:
                        self.bridge_sites.append(
                            _BridgeSite(ctx=ctx, binding=binding, offset=match.start())
                        )

    def finish(self) -> list[Contract]:
        out: list[Contract] = []
        for site in self.binding_sites:
            m = _BINDING_DIR_RE.match(site.name)
            if not m:
                continue
            role = "consumer" if m.group("dir") == "in" else "provider"
            out.append(
                topic_contract(
                    site.ctx,
                    name=site.destination,
                    broker=_BROKER,
                    kind=TOPIC_KIND_TOPIC,
                    role=role,
                    label=site.name,
                    origin=ContractOrigin.ROUTE_REGISTRATION,
                    offset=site.offset,
                )
            )
        for bridge in self.bridge_sites:
            binding = self.bindings.get(bridge.binding)
            if binding is None:
                continue
            out.append(
                topic_contract(
                    bridge.ctx,
                    name=binding.destination,
                    broker=_BROKER,
                    kind=TOPIC_KIND_TOPIC,
                    role="provider",
                    label="StreamBridge.send",
                    origin=ContractOrigin.ROUTE_REGISTRATION,
                    offset=bridge.offset,
                )
            )
        return out


class CloudStreamDialect:
    name = _BROKER
    extensions = _YAML_EXTENSIONS | _CODE_EXTENSIONS
    requires = ("destination", "StreamBridge")

    def repo_pass(self) -> _CloudStreamPass:
        return _CloudStreamPass()

    def extract(self, ctx: ScanContext) -> list[Contract]:
        """One file on its own (the extractor uses :meth:`repo_pass` instead)."""
        repo_pass = self.repo_pass()
        repo_pass.scan(ctx)
        return repo_pass.finish()


CLOUD_STREAM = CloudStreamDialect()

__all__ = ["CLOUD_STREAM"]
