"""What may run a C# method with no call written, for the unused-method pass."""

from __future__ import annotations

import re
from collections.abc import Collection
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import TYPE_CHECKING

from repowise.core.fs_walk import is_unity_project_root

from .contract_methods import (
    CSHARP_COLLECTION_MEMBERS,
    is_contract_method,
    is_csharp_runtime_name,
)
from .csharp_members import CSharpMembers
from .decorator_rules import csharp_attribute_caller
from .method_rules import MethodRules
from .symbol_rules import _ENTRY_POINT_SYMBOL_NAMES

if TYPE_CHECKING:
    from .analyzer import DeadCodeAnalyzer

#: A JSON-RPC target: the peer calls each public method by its name.
_RPC_TARGET = re.compile(rb"\bAddLocalRpcTarget\b|\bJsonRpc\s*\.\s*Attach\b|\bnew JsonRpc\s*\(")
#: An object a browser control gives to its page, whose script calls it by name, often in
#: another casing: CefSharp, WebView2, the ``WebBrowser`` control and the older web view.
_SCRIPT_TARGET = re.compile(
    rb"(?:\bJavascriptObjectRepository\s*\.\s*Register|\bRegister(?:Async)?JsObject"
    rb"|\bAddHostObjectToScript|\bAddWebAllowedObject)\s*\(\s*[^,;]+,"
    rb"\s*(?:\w+\s*:\s*)?(?P<given>[^,;]+)"
    rb"|\bObjectForScripting\s*=(?!=)\s*(?P<set>[^;]+)"
)
_CREATED = re.compile(rb"^\s*new\s+(?:\w+\.)*(\w+)")
_IN_ATTRIBUTE = re.compile(rb"(?m)^[ \t]*\[[^\n]*?\btypeof\(\s*([\w.]+)")
_DELEGATE = re.compile(rb"\bdelegate\s[^;{(]*?(\w+)\s*(?:<[^()]*>\s*)?\(")
#: A script of a Unity package, which has no project around it.
_UNITY = re.compile(rb"^[^\S\n]*(?:global\s+)?using\s+Unity(?:Engine|Editor)\b", re.MULTILINE)


class CSharpMethods(MethodRules):
    families = CSharpMembers
    lookups = frozenset({"GetMethod", "GetMethods", "GetRuntimeMethod", "InvokeMember"})
    collects = frozenset({"Add", "AddRange", "Enqueue", "Insert", "Push", "TryAdd"})
    built_start = re.compile(rb"\"(\w{2,})(?:\{|\"\s*\+)")
    built_end = re.compile(rb"(?:\}|\+\s*\")(_\w{2,})\"")
    members: CSharpMembers

    def __init__(self, ctx: DeadCodeAnalyzer) -> None:
        super().__init__(ctx)
        root = ctx._repo_root
        self._unity = {"": root is not None and is_unity_project_root(Path(root))}

    def judges(self, path: str, blob: bytes) -> bool:
        """Not in Unity projects and packages, where the engine calls methods by name and
        scenes bind them."""
        return not _UNITY.search(blob) and not self._in_unity(path.rpartition("/")[0])

    def _in_unity(self, folder: str) -> bool:
        root = self.ctx._repo_root
        if folder not in self._unity:
            above = self._in_unity(folder.rpartition("/")[0])
            self._unity[folder] = above or (
                root is not None and is_unity_project_root(Path(root) / folder)
            )
        return self._unity[folder]

    def is_held(self, node: str) -> bool:
        data = self.members.methods[node]
        owner = self.graph.nodes[self.members.owner(node)]
        return (
            self._is_named_by_a_host(data, owner)
            or self._answers_a_base(node, data.get("modifiers") or ())
            or self._is_exported(data, owner)
            or self._is_attached_property(data)
            or self._is_delegate(data)
        )

    def called_types(self, blob: bytes, types: AbstractSet[str]) -> AbstractSet[str]:
        """Those an attribute names or a page's script is given, or all beside a JSON-RPC target."""
        if _RPC_TARGET.search(blob):
            return types
        named = {m.rpartition(b".")[2].decode() for m in _IN_ATTRIBUTE.findall(blob)}
        return _script_targets(blob, types) | (types & named)

    def answers(self, node: str, base: str) -> bool:
        """Whether *node* implements or overrides *base*. ``CSharpMembers.bases`` goes by name,
        so a namesake with other parameters, or one that only hides the base's, is left out."""
        methods = self.members.methods
        if base not in self.members.bases(node) or _parameters(methods[node]) != _parameters(
            methods[base]
        ):
            return False
        owner = self.graph.nodes[self.members.owner(base)]
        return owner.get("kind") == "interface" or "override" in (methods[node].get("modifiers") or ())

    def _is_named_by_a_host(self, data: dict, owner: dict) -> bool:
        """A method the compiler, the runtime or an attribute's reader finds by its declaration."""
        name, modifiers = data["name"], data.get("modifiers") or ()
        return (
            not {"partial", "extern"}.isdisjoint(modifiers)
            or name in _ENTRY_POINT_SYMBOL_NAMES
            or is_contract_method(name, "method", "csharp", modifiers)
            or is_csharp_runtime_name(name, owner.get("name"))
            or csharp_attribute_caller(data.get("decorators") or (), owner.get("decorators") or ())
        )

    def _answers_a_base(self, node: str, modifiers: Collection[str]) -> bool:
        """A method that code outside the repository may call through a base or interface."""
        data, group = self.members.methods[node], self.members.type_of(node)
        if data.get("explicit_interface"):
            return True
        if "override" in modifiers and not self.members.bases(node):
            return True
        if data["name"] in CSHARP_COLLECTION_MEMBERS and self.members.is_collection(group):
            return True
        return self._has_outside_base(node)

    def _is_delegate(self, data: dict) -> bool:
        """A delegate type, which the parser reads as a method."""
        start = (data.get("start_line") or 1) - 1
        lines = self.ctx._source_map[data["file_path"]].split(b"\n", start + 3)
        found = _DELEGATE.search(b"\n".join(lines[start : start + 3]))
        return found is not None and found.group(1).decode() == data["name"]

    def _is_attached_property(self, data: dict) -> bool:
        """``GetDock`` or ``SetDock`` beside ``DockProperty`` or its registration: XAML calls it."""
        name = data["name"]
        if name[:3] not in ("Get", "Set") or "static" not in (data.get("modifiers") or ()):
            return False
        name = name[3:].encode()
        if not name:
            return False
        field = re.compile(rb"\b" + name + rb'Property\b|RegisterAttached\w*\(\s*"' + name + rb'"')
        return field.search(self.ctx._source_map[data["file_path"]]) is not None


def _parameters(data: dict) -> list[str]:
    """The parameter types a method's signature writes, without their names and defaults."""
    written = (data.get("signature") or "").partition("(")[2].rpartition(")")[0]
    # A comma inside ``Dictionary<K, V>`` splits it the same way on both sides.
    return [part.partition("=")[0].rpartition(" ")[0].strip() for part in written.split(",")]


def _script_targets(blob: bytes, types: AbstractSet[str]) -> AbstractSet[str]:
    """Which of *types* a C# file gives to the script of a page: the type it creates, or
    declares the given variable with. Every one the file names when it does not show that."""
    found: set[str] = set()
    for match in _SCRIPT_TARGET.finditer(blob):
        given = (match["given"] or match["set"]).strip()
        created = _CREATED.match(given)
        names = {created.group(1).decode()} if created else _declared_types(blob, given)
        found |= types & names if names else types
    return found


def _declared_types(blob: bytes, variable: bytes) -> set[str]:
    """Each type *blob* declares *variable* with or creates for it."""
    name = re.escape(variable.removeprefix(b"this.").rstrip(b") \t\r\n"))
    declared = re.findall(rb"\b(\w+)\??\s+" + name + rb"\s*[;=,){]", blob)
    created = re.findall(rb"\b" + name + rb"\s*=\s*new\s+(?:\w+\.)*(\w+)", blob)
    return {found.decode() for found in (*declared, *created)} - {"var", "return"}
