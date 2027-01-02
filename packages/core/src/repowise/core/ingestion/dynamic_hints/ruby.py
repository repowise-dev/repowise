"""Dynamic-hint extractor for Ruby reflective patterns."""

from __future__ import annotations

import re
from pathlib import Path

from .base import DynamicEdge, DynamicHintExtractor

# Ecosystem dirs on top of the shared prune set in _walk.PRUNED_DIRS.
_SKIP_DIRS = {"tmp", "log"}

# Object.send(:method) / .send("method") / .public_send(...)
_SEND_RE = re.compile(r"\.(?:public_)?send\s*\(\s*[:\"']([A-Za-z_]\w*)")
# Kernel.const_get / Object.const_get / SomeModule.const_get
_CONST_GET_RE = re.compile(r"const_get\s*\(\s*[:\"']?([A-Z]\w*)")
# define_method(:name) — runtime method definition
_DEFINE_METHOD_RE = re.compile(r"define_method\s*\(\s*[:\"']([A-Za-z_]\w*)")
# delegate :foo, to: :bar — ActiveSupport
_DELEGATE_RE = re.compile(r"delegate\s+:([A-Za-z_]\w*)\s*,\s*to:\s*:([A-Za-z_]\w*)")

# Constant/class declarations: class Foo / module Foo / Foo = Class.new
_CLASS_DECL_RE = re.compile(r"^[^\S\n]*(?:class|module)\s+([A-Z]\w*)", re.MULTILINE)
_METHOD_DECL_RE = re.compile(r"^[^\S\n]*def\s+(?:self\.)?([A-Za-z_]\w*)", re.MULTILINE)


class RubyDynamicHints(DynamicHintExtractor):
    """Discover Ruby reflective method dispatch and constant lookup."""

    name = "ruby"

    def extract(self, repo_root: Path) -> list[DynamicEdge]:
        edges: list[DynamicEdge] = []

        const_to_file: dict[str, str] = {}
        method_to_files: dict[str, list[str]] = {}
        rb_files: list[tuple[Path, str]] = []
        repo_root_resolved = repo_root.resolve()
        for src in self._rglob(repo_root, "*.rb"):
            try:
                rel_path = src.resolve().relative_to(repo_root_resolved)
            except ValueError:
                continue
            if any(part in _SKIP_DIRS for part in rel_path.parts):
                continue
            try:
                text = src.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            rel = rel_path.as_posix()
            rb_files.append((src, text))
            for match in _CLASS_DECL_RE.finditer(text):
                const_to_file.setdefault(match.group(1), rel)
            for match in _METHOD_DECL_RE.finditer(text):
                method_to_files.setdefault(match.group(1), []).append(rel)

        for src, text in rb_files:
            try:
                rel = src.resolve().relative_to(repo_root.resolve()).as_posix()
            except ValueError:
                continue

            seen_targets: set[tuple[str, str]] = set()

            def _emit(
                target: str,
                hint: str,
                *,
                seen_targets: set = seen_targets,
                rel: str = rel,
            ) -> None:
                key = (target, hint)
                if key in seen_targets:
                    return
                seen_targets.add(key)
                if target != rel:
                    edges.append(
                        DynamicEdge(
                            source=rel, target=target,
                            edge_type="dynamic_uses",
                            hint_source=f"{self.name}:{hint}",
                        )
                    )

            for match in _SEND_RE.finditer(text):
                for target in method_to_files.get(match.group(1), []):
                    _emit(target, "send")

            for match in _CONST_GET_RE.finditer(text):
                target = const_to_file.get(match.group(1))
                if target:
                    _emit(target, "const_get")

            for match in _DEFINE_METHOD_RE.finditer(text):
                # Self-emission only — define_method declares a method on the
                # current scope. Record as external symbol marker.
                edges.append(
                    DynamicEdge(
                        source=rel,
                        target=f"external:ruby_method:{match.group(1)}",
                        edge_type="dynamic_uses",
                        hint_source=f"{self.name}:define_method",
                    )
                )

            for match in _DELEGATE_RE.finditer(text):
                for target in method_to_files.get(match.group(1), []):
                    _emit(target, "delegate")

        return edges
